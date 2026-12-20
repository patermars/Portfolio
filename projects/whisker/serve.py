"""Whisker src/serve.py adapted to one game per browser worker.

The worker serializes requests, replacing the HTTP server, locks and cookies.
The game state and responses use the original web app's API.
"""

from collections import OrderedDict
from io import StringIO
import json
import logging
import secrets
import time
from typing import Any

import chess
import chess.pgn

import engine

logger = logging.getLogger(__name__)

TIME_CONTROLS = {
    "bullet": {(1, 0), (2, 1)},
    "blitz": {(3, 0), (5, 0), (5, 3)},
    "rapid": {(10, 0), (15, 10)},
}


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class ChessApp:
    def __init__(self, predict, report) -> None:
        self.game = None
        self.transposition_table = OrderedDict()
        self.predict = predict
        self.report = report

    async def handle(self, route: str, body: str) -> str:
        payload = json.loads(body)
        try:
            if route == "/api/engine-move":
                result = await self.play_engine_move()
            elif route == "/api/move":
                result = self.play_player_move(payload)
            elif route == "/api/new":
                result = self.new_game(payload)
            elif route == "/api/resign":
                result = self.resign()
            elif route == "/api/state":
                result = self.state()
            elif route == "/api/pgn":
                result = self.parse_pgn(payload)
            else:
                raise ApiError(404, "Unknown game command.")
        except ApiError as error:
            result = {"error": str(error), "status": error.status}
        return json.dumps(result)

    def state(self) -> dict[str, Any]:
        if self.game is None:
            return {"state": None}
        self._tick_clock(self.game)
        self._update_outcome(self.game)
        return {"state": self._serialize_session(self.game)}

    def parse_pgn(self, payload: dict[str, Any]) -> dict[str, Any]:
        pgn_text = payload.get("pgn")
        if not isinstance(pgn_text, str) or not pgn_text.strip():
            raise ApiError(400, "Paste a PGN game to review.")
        if len(pgn_text.encode("utf-8")) > 1_000_000:
            raise ApiError(413, "The PGN is too large to review.")

        try:
            game = chess.pgn.read_game(StringIO(pgn_text))
        except Exception:
            logger.exception("PGN parser failed")
            raise ApiError(400, "Could not read that PGN.") from None
        if game is None:
            raise ApiError(400, "No chess game was found in that PGN.")
        if game.errors:
            raise ApiError(400, "The PGN contains an invalid move.")

        board = game.board()
        history = []
        frames = [self._study_position(board)]
        for move in game.mainline_moves():
            if move not in board.legal_moves:
                raise ApiError(400, "The PGN contains a move that is illegal in its position.")
            color = "white" if board.turn == chess.WHITE else "black"
            number = board.fullmove_number
            san = board.san(move)
            board.push(move)
            history.append({"number": number, "color": color, "san": san})
            frames.append(self._study_position(board, move.uci()))
            if len(history) > 3000:
                raise ApiError(413, "The PGN has too many moves to review in one session.")
        if not history:
            raise ApiError(400, "That PGN does not contain any moves.")

        tag_names = ("Event", "Site", "Date", "Round", "White", "Black", "Result", "ECO")
        headers = {name: game.headers.get(name, "") for name in tag_names}
        frames[-1]["game_over"] = headers["Result"] not in ("", "*", "?")
        return {"study": {"headers": headers, "history": history, "frames": frames}}

    def _study_position(self, board: Any, last_move: str | None = None) -> dict[str, Any]:
        checked_king = board.king(board.turn) if board.is_check() else None
        return {
            "pieces": self._piece_map(board),
            "to_move": "white" if board.turn == chess.WHITE else "black",
            "last_move": last_move,
            "in_check": chess.square_name(checked_king) if checked_king is not None else None,
        }

    def new_game(self, payload: dict[str, Any]) -> dict[str, Any]:
        mode = str(payload.get("mode", "blitz"))
        try:
            minutes = int(payload.get("minutes", 5))
            increment = int(payload.get("increment", 0))
        except (TypeError, ValueError):
            raise ApiError(400, "Choose a supported time control.") from None
        if mode not in TIME_CONTROLS or (minutes, increment) not in TIME_CONTROLS[mode]:
            raise ApiError(400, "Choose one of the available time controls.")
        player_color = str(payload.get("player_color", "white"))
        if player_color == "random":
            player_color = secrets.choice(("white", "black"))
        if player_color not in {"white", "black"}:
            raise ApiError(400, "Choose white or black.")

        self.game = {
            "board": chess.Board(),
            "mode": mode,
            "minutes": minutes,
            "increment": increment,
            "player_color": player_color,
            "clocks_ms": {"white": minutes * 60_000, "black": minutes * 60_000},
            "history": [],
            "last_move": None,
            "result": None,
            "last_tick": time.monotonic(),
        }
        return {"state": self._serialize_session(self.game)}

    def play_player_move(self, payload: dict[str, Any]) -> dict[str, Any]:
        game = self.game
        if game is None:
            raise ApiError(409, "Start a game first.")
        self._tick_clock(game)
        self._update_outcome(game)
        if game["result"]:
            raise ApiError(409, "This game has ended.")
        board = game["board"]
        expected_turn = chess.WHITE if game["player_color"] == "white" else chess.BLACK
        if board.turn != expected_turn:
            raise ApiError(409, "Wait for Whisker to finish its move.")
        source = str(payload.get("from", ""))
        target = str(payload.get("to", ""))
        promotion = str(payload.get("promotion") or "q").lower()
        if promotion not in {"q", "r", "b", "n"}:
            raise ApiError(400, "Choose a valid promotion piece.")
        try:
            uci = source + target
            source_square = chess.parse_square(source)
            moving_piece = board.piece_at(source_square)
            if moving_piece and moving_piece.piece_type == chess.PAWN and self._is_promotion_rank(target):
                uci += promotion
            move = chess.Move.from_uci(uci)
        except (ValueError, TypeError):
            raise ApiError(400, "That move is not valid.") from None
        if move not in board.legal_moves:
            raise ApiError(400, "That move is not legal in this position.")

        self._push_move(game, move)
        self._add_increment(game, "white" if expected_turn else "black")
        self._update_outcome(game)
        return {"state": self._serialize_session(game)}

    async def play_engine_move(self) -> dict[str, Any]:
        game = self.game
        if game is None:
            raise ApiError(409, "Start a game first.")
        self._tick_clock(game)
        self._update_outcome(game)
        if game["result"]:
            return {"state": self._serialize_session(game)}
        expected_turn = chess.WHITE if game["player_color"] == "white" else chess.BLACK
        if game["board"].turn == expected_turn:
            raise ApiError(409, "It is your turn.")
        await self._play_engine_turn(game)
        self._update_outcome(game)
        return {"state": self._serialize_session(game)}

    def resign(self) -> dict[str, Any]:
        game = self.game
        if game is None or game["result"]:
            raise ApiError(409, "There is no active game to resign.")
        self._tick_clock(game)
        if game["result"]:
            return {"state": self._serialize_session(game)}
        winner = "black" if game["player_color"] == "white" else "white"
        game["result"] = {
            "winner": winner,
            "message": f"{winner.capitalize()} wins by resignation.",
            "termination": "resignation",
        }
        return {"state": self._serialize_session(game)}

    async def _play_engine_turn(self, game: dict[str, Any]) -> None:
        board = game["board"]
        engine_color = "white" if board.turn == chess.WHITE else "black"
        legal_moves = list(board.legal_moves)
        if not legal_moves:
            self._update_outcome(game)
            return

        self._settle_clock_at(game, time.monotonic())
        if game["result"]:
            return
        budget = engine.clock_time_budget(game["clocks_ms"][engine_color], game["increment"] * 1000)
        result = await engine.analyse_position(
            board,
            self.predict,
            candidates=legal_moves,
            time_limit_seconds=budget,
            transposition_table=self.transposition_table,
        )
        self.report(result.depth, result.nodes, round(result.elapsed * 1000))
        move = result.lines[0].move if result.lines else None
        self._settle_clock_at(game, time.monotonic())
        if game["result"]:
            return
        if move is None or move not in board.legal_moves:
            game["result"] = {
                "winner": game["player_color"],
                "message": "Whisker could not choose a legal move.",
                "termination": "engine_error",
            }
            return
        self._push_move(game, move)
        self._add_increment(game, engine_color)

    def _push_move(self, game: dict[str, Any], move: Any) -> None:
        board = game["board"]
        color = "white" if board.turn == chess.WHITE else "black"
        number = board.fullmove_number
        san = board.san(move)
        board.push(move)
        game["history"].append({"number": number, "color": color, "san": san})
        game["last_move"] = move.uci()
        game["last_tick"] = time.monotonic()

    def _add_increment(self, game: dict[str, Any], color: str) -> None:
        game["clocks_ms"][color] += game["increment"] * 1000

    def _tick_clock(self, game: dict[str, Any]) -> None:
        if game["result"] is None:
            self._settle_clock_at(game, time.monotonic())

    def _settle_clock_at(self, game: dict[str, Any], now: float) -> None:
        if game["result"] is not None:
            return
        color = "white" if game["board"].turn == chess.WHITE else "black"
        elapsed_ms = max(0, int((now - game["last_tick"]) * 1000))
        game["clocks_ms"][color] = max(0, game["clocks_ms"][color] - elapsed_ms)
        game["last_tick"] = now
        if game["clocks_ms"][color] <= 0:
            winner = "black" if color == "white" else "white"
            game["result"] = {
                "winner": winner,
                "message": f"{winner.capitalize()} wins on time.",
                "termination": "time",
            }

    def _update_outcome(self, game: dict[str, Any]) -> None:
        if game["result"] is not None:
            return
        outcome = game["board"].outcome()
        if outcome is None:
            return
        winner = None
        if outcome.winner is not None:
            winner = "white" if outcome.winner == chess.WHITE else "black"
        termination = outcome.termination.name.lower().replace("_", " ")
        if winner is None:
            message = f"Draw by {termination}."
        elif outcome.termination == chess.Termination.CHECKMATE:
            message = f"{winner.capitalize()} wins by checkmate."
        else:
            message = f"{winner.capitalize()} wins by {termination}."
        game["result"] = {"winner": winner, "message": message, "termination": termination}

    def _serialize_session(self, game: dict[str, Any]) -> dict[str, Any]:
        board = game["board"]
        legal_moves = []
        expected_turn = chess.WHITE if game["player_color"] == "white" else chess.BLACK
        if game["result"] is None and board.turn == expected_turn:
            legal_moves = [move.uci() for move in board.legal_moves]
        time_control = f"{game['minutes']}|{game['increment']}"
        return {
            "started": True,
            "mode": game["mode"],
            "time_control": time_control,
            "player_color": game["player_color"],
            "to_move": "white" if board.turn == chess.WHITE else "black",
            "pieces": self._piece_map(board),
            "legal_moves": legal_moves,
            "history": game["history"],
            "clocks_ms": dict(game["clocks_ms"]),
            "last_move": game["last_move"],
            "in_check": chess.square_name(board.king(board.turn)) if board.is_check() else None,
            "result": game["result"],
            "pgn": self._export_pgn(game) if game["result"] else None,
        }

    def _export_pgn(self, game: dict[str, Any]) -> str:
        record = chess.pgn.Game.from_board(game["board"])
        player = game["player_color"]
        record.headers.update({
            "Event": "Whisker browser game",
            "White": "You" if player == "white" else "Whisker",
            "Black": "Whisker" if player == "white" else "You",
            "TimeControl": f"{game['minutes'] * 60}+{game['increment']}",
            "Result": {"white": "1-0", "black": "0-1", None: "1/2-1/2"}[game["result"]["winner"]],
        })
        return str(record)

    def _piece_map(self, board: Any) -> dict[str, dict[str, str]]:
        return {
            chess.square_name(square): {
                "color": "white" if piece.color == chess.WHITE else "black",
                "type": piece.symbol().lower(),
            }
            for square, piece in board.piece_map().items()
        }

    @staticmethod
    def _is_promotion_rank(square: str) -> bool:
        return len(square) == 2 and square[1] in {"1", "8"}


async def model(planes):
    # Materialize the two ONNX outputs in Python before caching this prediction.
    from inference import predict
    outputs = await predict(planes)
    return outputs.to_py()
