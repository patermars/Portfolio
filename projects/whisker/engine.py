"""Whisker browser search, adapted from patermars/Whisker src/engine.py.

Keep the search and scoring in Python. Only evaluation crosses to the
asynchronous ONNX runtime, which runs alongside Python in the same worker.
"""

from __future__ import annotations

from array import array
from collections import OrderedDict
from dataclasses import dataclass
import math
import time
from typing import Any, Awaitable, Callable

import chess
import chess.polyglot


Predict = Callable[[array], Awaitable[tuple[memoryview, float]]]


def encode_board(board: chess.Board) -> array:
    """src/prepare_data.py's 18 planes in contiguous float32, a1 first."""
    planes = array("f", [0]) * (18 * 64)
    for square, piece in board.piece_map().items():
        plane = (0 if piece.color == chess.WHITE else 6) + piece.piece_type - 1
        planes[plane * 64 + square] = 1
    for color, plane in [(chess.WHITE, 12), (chess.BLACK, 14)]:
        if board.has_kingside_castling_rights(color):
            planes[plane * 64:(plane + 1) * 64] = array("f", [1]) * 64
        if board.has_queenside_castling_rights(color):
            planes[(plane + 1) * 64:(plane + 2) * 64] = array("f", [1]) * 64
    if board.ep_square is not None:
        planes[16 * 64 + board.ep_square] = 1
    if board.turn == chess.WHITE:
        planes[17 * 64:] = array("f", [1]) * 64
    return planes


MAX_BROWSER_THINK_TIME_SECONDS = 1.0
MIN_THINK_TIME_SECONDS = 0.02
MAX_QUIESCENCE_DEPTH = 8
DEFAULT_TT_ENTRIES = 32_768
MATE_SCORE_THRESHOLD = 0.98
SEARCH_EPSILON = 1e-6


@dataclass(frozen=True)
class TTEntry:
    depth: int
    score: float
    bound: int
    best_move: chess.Move | None


@dataclass(frozen=True)
class SearchLine:
    move: chess.Move
    score: float
    pv: tuple[chess.Move, ...]


@dataclass(frozen=True)
class SearchResult:
    lines: tuple[SearchLine, ...]
    depth: int
    nodes: int
    elapsed: float


TT_EXACT = 0
TT_LOWER = 1
TT_UPPER = 2
TTKey = tuple[int, int, int]


class _SearchTimeout(Exception):
    """Raised internally when a search reaches its time budget."""


def clock_time_budget(
    remaining_ms: int,
    increment_ms: int = 0,
    moves_to_go: int = 30,
    maximum_seconds: float | None = MAX_BROWSER_THINK_TIME_SECONDS,
) -> float:
    """Allocate a per-move budget, optionally applying a product-specific cap."""
    remaining = max(0, remaining_ms) / 1000.0
    increment = max(0, increment_ms) / 1000.0
    moves = max(8, moves_to_go)
    allocation = remaining / (moves + 5) + increment * 0.8
    allocation = max(MIN_THINK_TIME_SECONDS, allocation)
    return min(maximum_seconds, allocation) if maximum_seconds is not None else allocation


def _material_and_endgame_score(board: chess.Board) -> tuple[float, float]:
    """Return a white-perspective heuristic score and remaining phase weight."""
    piece_values = {
        chess.PAWN: 1.0,
        chess.KNIGHT: 3.15,
        chess.BISHOP: 3.3,
        chess.ROOK: 5.0,
        chess.QUEEN: 9.0,
    }
    phase_values = {
        chess.KNIGHT: 1,
        chess.BISHOP: 1,
        chess.ROOK: 2,
        chess.QUEEN: 4,
    }
    score = 0.0
    phase = 0
    pawns_by_color = {
        chess.WHITE: list(board.pieces(chess.PAWN, chess.WHITE)),
        chess.BLACK: list(board.pieces(chess.PAWN, chess.BLACK)),
    }

    for square, piece in board.piece_map().items():
        if piece.piece_type in piece_values:
            value = piece_values[piece.piece_type]
            score += value if piece.color == chess.WHITE else -value
            phase += phase_values.get(piece.piece_type, 0)
        elif piece.piece_type == chess.KING:
            file_index = chess.square_file(square)
            rank_index = chess.square_rank(square)
            center_distance = max(abs(file_index - 3.5), abs(rank_index - 3.5))
            centrality = (3.5 - center_distance) / 3.5
            score += (0.22 * centrality) if piece.color == chess.WHITE else -(0.22 * centrality)

    kings = {color: board.king(color) for color in (chess.WHITE, chess.BLACK)}

    # Reward passed-pawn progress, support, and promotion races. These terms
    # matter most when there is little material left, where one tempo decides
    # whether the defender can reach the promotion square.
    for color in (chess.WHITE, chess.BLACK):
        enemy_pawns = pawns_by_color[not color]
        sign = 1.0 if color == chess.WHITE else -1.0
        for square in pawns_by_color[color]:
            file_index = chess.square_file(square)
            rank_index = chess.square_rank(square)
            direction = 1 if color == chess.WHITE else -1
            is_passed = not any(
                abs(chess.square_file(enemy_square) - file_index) <= 1
                and (chess.square_rank(enemy_square) - rank_index) * direction > 0
                for enemy_square in enemy_pawns
            )
            if is_passed:
                progress = rank_index - 1 if color == chess.WHITE else 6 - rank_index
                promotion_rank = 7 if color == chess.WHITE else 0
                promotion_steps = abs(promotion_rank - rank_index)
                enemy_king = kings[not color]
                own_king = kings[color]
                enemy_distance = max(
                    abs(chess.square_file(enemy_king) - file_index),
                    abs(chess.square_rank(enemy_king) - promotion_rank),
                ) if enemy_king is not None else 7
                own_distance = max(
                    abs(chess.square_file(own_king) - file_index),
                    abs(chess.square_rank(own_king) - rank_index),
                ) if own_king is not None else 7
                race_margin = max(-4, min(4, enemy_distance - promotion_steps))
                support = max(0, 4 - own_distance) * 0.025
                score += sign * (
                    0.12
                    + 0.035 * progress * progress
                    + 0.055 * race_margin
                    + support
                )

    white_material = sum(
        piece_values[piece.piece_type]
        for piece in board.piece_map().values()
        if piece.color == chess.WHITE and piece.piece_type in piece_values
    )
    black_material = sum(
        piece_values[piece.piece_type]
        for piece in board.piece_map().values()
        if piece.color == chess.BLACK and piece.piece_type in piece_values
    )
    material_advantage = white_material - black_material
    white_king = board.king(chess.WHITE)
    black_king = board.king(chess.BLACK)
    if white_king is not None and black_king is not None and abs(material_advantage) >= 1.0:
        king_distance = max(
            abs(chess.square_file(white_king) - chess.square_file(black_king)),
            abs(chess.square_rank(white_king) - chess.square_rank(black_king)),
        )
        approach_bonus = (7 - king_distance) * (0.04 if phase <= 8 else 0.025)
        score += approach_bonus if material_advantage > 0 else -approach_bonus

        if phase <= 8:
            advantaged_color = chess.WHITE if material_advantage > 0 else chess.BLACK
            disadvantaged_king = kings[not advantaged_color]
            if disadvantaged_king is not None:
                edge_distance = min(
                    chess.square_file(disadvantaged_king),
                    7 - chess.square_file(disadvantaged_king),
                    chess.square_rank(disadvantaged_king),
                    7 - chess.square_rank(disadvantaged_king),
                )
                edge_bonus = (3.5 - edge_distance) * 0.025
                score += edge_bonus if advantaged_color == chess.WHITE else -edge_bonus

    return score, min(24.0, float(phase))


class _NeuralSearch:
    """Policy-guided alpha-beta search with iterative-deepening support."""

    def __init__(
        self,
        model: Predict,
        deadline: float | None,
        transposition_table: OrderedDict[TTKey, TTEntry] | None = None,
        max_tt_entries: int = DEFAULT_TT_ENTRIES,
    ) -> None:
        self.model = model
        self.deadline = deadline
        self.tt = transposition_table if transposition_table is not None else OrderedDict()
        self.max_tt_entries = max_tt_entries
        self.history: dict[tuple[chess.Color, int, int], int] = {}
        self.killers: dict[int, list[chess.Move]] = {}
        self.prediction_cache: OrderedDict[tuple[int, int], tuple[memoryview, float]] = OrderedDict()
        self.max_prediction_cache_entries = 4096
        self.nodes = 0

    def _check_time(self) -> None:
        if self.deadline is not None and time.perf_counter() >= self.deadline:
            raise _SearchTimeout

    async def _predict(self, board: chess.Board) -> tuple[memoryview, float]:
        self._check_time()
        # The network sees the en-passant plane even when the target cannot be
        # captured, while Polyglot hashes may omit that target. Include it here.
        key = (chess.polyglot.zobrist_hash(board), board.ep_square or -1)
        cached = self.prediction_cache.get(key)
        if cached is not None:
            self.prediction_cache.move_to_end(key)
            return cached
        prediction = await self.model(encode_board(board))
        self.prediction_cache[key] = prediction
        self.prediction_cache.move_to_end(key)
        while len(self.prediction_cache) > self.max_prediction_cache_entries:
            self.prediction_cache.popitem(last=False)
        return prediction

    @staticmethod
    def _terminal_score(board: chess.Board, ply: int) -> float | None:
        outcome = board.outcome(claim_draw=True)
        if outcome is None:
            return None
        if outcome.winner is None:
            return 0.0
        return (1.0 - 0.001 * ply) if outcome.winner == board.turn else (-1.0 + 0.001 * ply)

    def _find_mate_in_one(
        self,
        board: chess.Board,
        moves: list[chess.Move] | None = None,
    ) -> chess.Move | None:
        """Return a legal move that checkmates immediately, if one exists."""
        for move in moves if moves is not None else board.legal_moves:
            self._check_time()
            if not board.gives_check(move):
                continue
            board.push(move)
            try:
                if board.is_checkmate():
                    return move
            finally:
                board.pop()
        return None

    def _allows_mate_in_one(self, board: chess.Board, move: chess.Move) -> bool:
        board.push(move)
        try:
            return self._find_mate_in_one(board) is not None
        finally:
            board.pop()

    def _evaluate(self, board: chess.Board, network_value: float) -> float:
        heuristic, phase = _material_and_endgame_score(board)
        conventional = math.tanh(heuristic / 4.0)
        endgame_fraction = max(0.0, (12.0 - phase) / 12.0)
        heuristic_weight = 0.10 + 0.25 * endgame_fraction
        side_sign = 1.0 if board.turn == chess.WHITE else -1.0
        return (1.0 - heuristic_weight) * network_value + heuristic_weight * conventional * side_sign

    @staticmethod
    def _move_index(move: chess.Move) -> int:
        return move.from_square * 64 + move.to_square

    @staticmethod
    def _tt_key(board: chess.Board) -> TTKey:
        # Rule-50 and en-passant state affect draw and neural-evaluation results.
        return chess.polyglot.zobrist_hash(board), board.halfmove_clock, board.ep_square or -1

    @staticmethod
    def _score_to_tt(score: float, ply: int) -> float:
        if score >= MATE_SCORE_THRESHOLD:
            return score + ply * 0.001
        if score <= -MATE_SCORE_THRESHOLD:
            return score - ply * 0.001
        return score

    @staticmethod
    def _score_from_tt(score: float, ply: int) -> float:
        if score >= MATE_SCORE_THRESHOLD:
            return score - ply * 0.001
        if score <= -MATE_SCORE_THRESHOLD:
            return score + ply * 0.001
        return score

    def _store_tt(
        self,
        key: TTKey,
        depth: int,
        score: float,
        bound: int,
        best_move: chess.Move | None,
        ply: int,
    ) -> None:
        old = self.tt.get(key)
        if old is not None and old.depth > depth and bound != TT_EXACT:
            self.tt.move_to_end(key)
            return
        self.tt[key] = TTEntry(depth, self._score_to_tt(score, ply), bound, best_move)
        self.tt.move_to_end(key)
        while len(self.tt) > self.max_tt_entries:
            self.tt.popitem(last=False)

    def _move_order_score(
        self,
        board: chess.Board,
        move: chess.Move,
        logits: memoryview,
        tt_move: chess.Move | None,
        ply: int = 0,
    ) -> float:
        if move == tt_move:
            return 1_000_000_000.0
        capture = board.is_capture(move)
        victim = board.piece_at(move.to_square)
        if board.is_en_passant(move):
            victim_value = 1
        else:
            victim_value = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
                            chess.ROOK: 5, chess.QUEEN: 9}.get(
                                victim.piece_type, 0
                            ) if victim else 0
        mover = board.piece_at(move.from_square)
        mover_value = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
                       chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 20}.get(
                           mover.piece_type, 0
                       ) if mover else 0
        capture_score = 50_000 + 100 * victim_value - mover_value if capture else 0
        promotion_score = (40_000 + {chess.QUEEN: 900, chess.ROOK: 500,
                                     chess.BISHOP: 330, chess.KNIGHT: 315}.get(
                                         move.promotion, 0
                                     )) if move.promotion else 0
        gives_check = int(board.gives_check(move))
        history_score = self.history.get((board.turn, move.from_square, move.to_square), 0)
        killer_moves = self.killers.get(ply, ())
        killer_score = 30_000 - 1000 * killer_moves.index(move) if move in killer_moves else 0
        policy_score = logits[self._move_index(move)]
        return float(
            capture_score + promotion_score + killer_score + gives_check * 20_000
            + min(10_000, history_score) + float(policy_score)
        )

    def _ordered_moves(
        self,
        board: chess.Board,
        moves: list[chess.Move],
        logits: memoryview,
        *,
        tt_move: chess.Move | None = None,
        pv_move: chess.Move | None = None,
        root: bool = False,
        ply: int = 0,
    ) -> list[chess.Move]:
        if not moves:
            return []
        ranked = sorted(
            moves,
            key=lambda move: (
                int(move == tt_move),
                int(move == pv_move),
                self._move_order_score(board, move, logits, tt_move, ply),
            ),
            reverse=True,
        )
        return ranked

    async def _quiescence(
        self,
        board: chess.Board,
        alpha: float,
        beta: float,
        ply: int,
        remaining: int,
        logits: memoryview,
        network_value: float,
    ) -> float:
        self._check_time()
        self.nodes += 1
        terminal = self._terminal_score(board, ply)
        if terminal is not None:
            return terminal
        if self._find_mate_in_one(board) is not None:
            return 1.0 - 0.001 * (ply + 1)
        stand_pat = self._evaluate(board, network_value)
        in_check = board.is_check()
        if not in_check:
            if stand_pat >= beta:
                return stand_pat
            alpha = max(alpha, stand_pat)
            if remaining <= 0:
                return stand_pat
            moves = [move for move in board.legal_moves
                     if board.is_capture(move) or move.promotion is not None or board.gives_check(move)]
        else:
            moves = list(board.legal_moves)
        moves = self._ordered_moves(board, moves, logits, ply=ply)
        best = -math.inf if in_check else stand_pat
        for move in moves:
            self._check_time()
            board.push(move)
            try:
                if in_check and remaining <= 0:
                    terminal_child = self._terminal_score(board, ply + 1)
                    if terminal_child is not None:
                        score = -terminal_child
                    else:
                        _, child_value = await self._predict(board)
                        score = -self._evaluate(board, child_value)
                else:
                    child_logits, child_value = await self._predict(board)
                    score = -await self._quiescence(
                        board, -beta, -alpha, ply + 1, remaining - 1, child_logits, child_value
                    )
            finally:
                board.pop()
            best = max(best, score)
            alpha = max(alpha, score)
            if alpha >= beta:
                break
        return best

    async def _negamax(
        self,
        board: chess.Board,
        depth: int,
        alpha: float,
        beta: float,
        ply: int,
    ) -> float:
        self._check_time()
        self.nodes += 1
        terminal = self._terminal_score(board, ply)
        if terminal is not None:
            return terminal
        if self._find_mate_in_one(board) is not None:
            return 1.0 - 0.001 * (ply + 1)

        key = self._tt_key(board)
        repeated = board.is_repetition(2) if board.halfmove_clock else False
        entry = self.tt.get(key) if not repeated else None
        tt_move = entry.best_move if entry is not None else None
        alpha_original = alpha
        if entry is not None and entry.depth >= depth:
            cached = self._score_from_tt(entry.score, ply)
            if entry.bound == TT_EXACT:
                self.tt.move_to_end(key)
                return cached
            if entry.bound == TT_LOWER and cached >= beta:
                self.tt.move_to_end(key)
                return cached
            if entry.bound == TT_UPPER and cached <= alpha:
                self.tt.move_to_end(key)
                return cached

        logits, network_value = await self._predict(board)
        if depth <= 0:
            return await self._quiescence(
                board, alpha, beta, ply, MAX_QUIESCENCE_DEPTH, logits, network_value
            )

        in_check = board.is_check()
        moves = self._ordered_moves(
            board, list(board.legal_moves), logits, tt_move=tt_move, ply=ply
        )
        if not moves:
            return -1.0 if board.is_check() else 0.0
        best = -math.inf
        best_move = None
        for index, move in enumerate(moves):
            self._check_time()
            quiet = not board.is_capture(move) and move.promotion is None and not board.gives_check(move)
            board.push(move)
            try:
                if index == 0:
                    score = -await self._negamax(board, depth - 1, -beta, -alpha, ply + 1)
                elif depth >= 3 and index >= 3 and quiet and not in_check:
                    # Search late quiet moves one ply shallower first. Re-search
                    # at full depth whenever the reduced line improves alpha.
                    score = -await self._negamax(
                        board, depth - 2, -alpha - SEARCH_EPSILON, -alpha, ply + 1
                    )
                    if score > alpha:
                        score = -await self._negamax(
                            board, depth - 1, -beta, -alpha, ply + 1
                        )
                else:
                    score = -await self._negamax(
                        board, depth - 1, -alpha - SEARCH_EPSILON, -alpha, ply + 1
                    )
                    if alpha < score < beta:
                        score = -await self._negamax(board, depth - 1, -beta, -alpha, ply + 1)
            finally:
                board.pop()
            if score > best:
                best, best_move = score, move
            alpha = max(alpha, score)
            if alpha >= beta:
                if quiet:
                    hkey = (board.turn, move.from_square, move.to_square)
                    self.history[hkey] = min(32_000, self.history.get(hkey, 0) + depth * depth * 32)
                    killers = self.killers.setdefault(ply, [])
                    if move not in killers:
                        killers.insert(0, move)
                        del killers[2:]
                break

        if not repeated:
            bound = TT_UPPER if best <= alpha_original else TT_LOWER if best >= beta else TT_EXACT
            self._store_tt(key, depth, best, bound, best_move, ply)
        return best

    def _extract_pv(
        self,
        board: chess.Board,
        first_move: chess.Move,
        depth: int,
    ) -> tuple[chess.Move, ...]:
        pv = [first_move]
        pushed = 0
        seen = {self._tt_key(board)}
        try:
            board.push(first_move)
            pushed += 1
            for _ in range(max(0, depth - 1)):
                key = self._tt_key(board)
                if key in seen:
                    break
                seen.add(key)
                entry = self.tt.get(key)
                move = entry.best_move if entry is not None else None
                if move is None or move not in board.legal_moves:
                    break
                pv.append(move)
                board.push(move)
                pushed += 1
        finally:
            for _ in range(pushed):
                board.pop()
        return tuple(pv)

    async def _root_search(
        self,
        board: chess.Board,
        root_moves: list[chess.Move],
        depth: int,
        alpha: float,
        beta: float,
        multipv: int,
        pv_hint: chess.Move | None,
    ) -> list[SearchLine]:
        logits, _ = await self._predict(board)
        alpha_original = alpha
        root_key = self._tt_key(board)
        root_entry = self.tt.get(root_key)
        tt_move = root_entry.best_move if root_entry is not None else None
        moves = self._ordered_moves(
            board, root_moves, logits, tt_move=tt_move, pv_move=pv_hint, root=True
        )
        lines: list[SearchLine] = []
        best_score = -math.inf
        best_move = None
        for index, move in enumerate(moves):
            self._check_time()
            board.push(move)
            try:
                if multipv > 1 or index == 0:
                    score = -await self._negamax(board, depth - 1, -beta, -alpha, 1)
                else:
                    score = -await self._negamax(board, depth - 1, -alpha - 1e-6, -alpha, 1)
                    if alpha < score < beta:
                        score = -await self._negamax(board, depth - 1, -beta, -alpha, 1)
            finally:
                board.pop()
            pv = self._extract_pv(board, move, depth)
            lines.append(SearchLine(move, score, pv))
            if score > best_score:
                best_score, best_move = score, move
            if multipv == 1:
                alpha = max(alpha, score)
                if alpha >= beta:
                    break
        if best_move is not None:
            bound = TT_UPPER if best_score <= alpha_original else TT_LOWER if best_score >= beta else TT_EXACT
            self._store_tt(root_key, depth, best_score, bound, best_move, 0)
        lines.sort(key=lambda line: line.score, reverse=True)
        return lines[:multipv]


async def analyse_position(
    board: chess.Board,
    model: Predict,
    candidates: list[chess.Move] | None = None,
    time_limit_seconds: float | None = MAX_BROWSER_THINK_TIME_SECONDS,
    max_depth: int | None = None,
    multipv: int = 1,
    transposition_table: OrderedDict[TTKey, TTEntry] | None = None,
    max_tt_entries: int = DEFAULT_TT_ENTRIES,
    info_callback: Any = None,
) -> SearchResult:
    """Search a position and retain the last completed principal variations."""
    legal_moves = candidates if candidates is not None else list(board.legal_moves)
    if not legal_moves:
        return SearchResult((), 0, 0, 0.0)

    multipv = max(1, min(int(multipv), len(legal_moves)))
    if time_limit_seconds is not None:
        time_limit_seconds = max(MIN_THINK_TIME_SECONDS, time_limit_seconds)
    started = time.perf_counter()
    search = _NeuralSearch(
        model,
        started + time_limit_seconds if time_limit_seconds is not None else None,
        transposition_table=transposition_table,
        max_tt_entries=max_tt_entries,
    )
    fallback = max(legal_moves, key=lambda move: int(move.promotion == chess.QUEEN))
    best_lines = [SearchLine(fallback, 0.0, (fallback,))]
    completed_depth = 0
    try:
        mate_move = search._find_mate_in_one(board, legal_moves)
        if mate_move is not None:
            return SearchResult((SearchLine(mate_move, 1.0, (mate_move,)),), 1, search.nodes,
                                time.perf_counter() - started)

        logits, value = await search._predict(board)
        fallback = max(
            legal_moves,
            key=lambda move: (logits[search._move_index(move)],
                              int(move.promotion == chess.QUEEN)),
        )
        best_lines = [SearchLine(fallback, search._evaluate(board, value), (fallback,))]

        safe_moves: list[chess.Move] = []
        try:
            for move in legal_moves:
                search._check_time()
                if not search._allows_mate_in_one(board, move):
                    safe_moves.append(move)
        except _SearchTimeout:
            safe_moves = []
        if safe_moves:
            legal_moves = safe_moves
            fallback = max(
                legal_moves,
                key=lambda move: (logits[search._move_index(move)],
                                  int(move.promotion == chess.QUEEN)),
            )
            best_lines = [SearchLine(fallback, search._evaluate(board, value), (fallback,))]

        previous_score = best_lines[0].score
        previous_move = fallback
        depth_limit = max_depth
        depth = 1
        while depth_limit is None or depth <= depth_limit:
            try:
                if multipv > 1:
                    lines = await search._root_search(
                        board, legal_moves, depth, -math.inf, math.inf, multipv, previous_move
                    )
                else:
                    delta = 0.15
                    alpha = max(-1.1, previous_score - delta)
                    beta = min(1.1, previous_score + delta)
                    while True:
                        lines = await search._root_search(
                            board, legal_moves, depth, alpha, beta, 1, previous_move
                        )
                        score = lines[0].score
                        if score <= alpha and alpha > -1.1:
                            alpha = max(-1.1, alpha - delta)
                            delta *= 2
                        elif score >= beta and beta < 1.1:
                            beta = min(1.1, beta + delta)
                            delta *= 2
                        else:
                            break
            except _SearchTimeout:
                break

            if lines:
                best_lines = lines
                previous_score = lines[0].score
                previous_move = lines[0].move
                completed_depth = depth
                if info_callback is not None:
                    info_callback(SearchResult(
                        tuple(lines), depth, search.nodes, time.perf_counter() - started
                    ))
            if search.deadline is not None and time.perf_counter() >= search.deadline:
                break
            depth += 1
    except _SearchTimeout:
        pass

    return SearchResult(
        tuple(best_lines), completed_depth, search.nodes, time.perf_counter() - started
    )
