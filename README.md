# Aryan Kumar Sinha’s portfolio

[Portfolio](https://patermars.is-a.dev/) · [Projects](https://patermars.is-a.dev/#projects)

GitHub Pages can serve this portfolio from the repository root without a build step. The project pages use HTML, CSS and JavaScript. Whisker also runs Python and a neural network in a browser worker.

## Local preview

Run `python3 -m http.server 8000 --bind 127.0.0.1` from this directory and open [localhost:8000](http://localhost:8000/). The contact form points to the live Formspree endpoint even during local preview.

## Layout

- `index.html` contains the homepage and project cards.
- `projects/` contains the standalone case studies, including `projects/whisker.html`. The playable board and its engine live together in `projects/whisker/`.
- `assets/css/styles.css` holds the shared theme, typography and homepage styles. `projects.css` adds the case study layout.
- `assets/js/theme.js` remembers the theme across pages. Only the homepage loads `script.js` for navigation, animations and the contact form.
- `assets/images/` contains the portrait, favicon and project illustrations.
- `assets/models/whisker/` contains the versioned ONNX model.
- `resume.pdf` and `CNAME` stay at the root to preserve the résumé URL and custom domain.

## SG Place Watch

The [demo map](http://127.0.0.1:8000/projects/sg-place-watch/) uses the original SG Place Watch template under its [MIT license](projects/sg-place-watch/SG-PWATCH-LICENSE.txt). It reads saved restaurant data directly in the browser. The scores and closure locations are examples. To refresh the demo, copy SG-PWatch’s `output/results.json` to `projects/sg-place-watch/results.json` and update the date in the adjacent `index.html`.

## Play Whisker

Open the [Whisker case study](http://127.0.0.1:8000/projects/whisker.html) using the preview above and choose **Play against Whisker** to open the [board](http://127.0.0.1:8000/projects/whisker/). Select a clock and a side, then choose **Start game**. As White, try **e2** followed by **e4**. You can click, drag, tap, or use the arrow keys and Enter. Select another move during Whisker’s turn to queue a premove. Use **Save PGN** after the game and the file icon to replay a game. Refreshing the page clears the current game.

The board adapts [Whisker’s original web app and Python source](https://github.com/patermars/Whisker/tree/be7b32a9996603899733f837c12a5cc34e68e60e/src). The case study loads independently of the game and model.

- The page loads the original `src/web` interface first. `backend.js` sends its game commands to `worker.js` in the current tab. Moves and PGNs stay on the device.
- The worker runs the game logic from `serve.py` in Pyodide. `engine.py` keeps Whisker’s iterative deepening, alpha-beta search, position cache, tactical search and one-second browser budget. Depth counts completed half-moves. Slower devices can reach different depths and play different moves.
- `inference.js` runs the public 18.9 MB model with ONNX Runtime Web. It tests the WebGPU result against a known prediction and falls back to WebAssembly on the CPU when needed. Both clocks wait for setup. The browser caches the model when storage is available. PGN review only needs Python and the chess rules.
- Serve the files over HTTPS or localhost. The first run needs access to jsDelivr for Pyodide 314.0.8 and ONNX Runtime Web 1.31.1 in addition to the model download. Hosting only needs static file delivery. There is no AWS inference service, API key or Python server to configure.

Run the offline game and search tests with `python3 -B -m unittest discover -s tests` using Python 3.11 or newer. They import the same bundled chess library as the browser. To check the actual model, start a game as Black and verify that the board shows Whisker’s opening move, the active provider and search statistics.

<details>
<summary>Rebuild the model from the Whisker checkpoint</summary>

The export uses [best_checkpoint.pt](https://github.com/patermars/Whisker/blob/be7b32a9996603899733f837c12a5cc34e68e60e/checkpoints/best_checkpoint.pt) at the revision above. From the Whisker repository root, use its training dependencies plus `onnx` and `onnxscript`. This creates a single FP32 model with the original board encoding, policy logits and position value.

```python
import torch
from src.train import Whisker

checkpoint = torch.load("checkpoints/best_checkpoint.pt", map_location="cpu", weights_only=True)
model = Whisker(channels=128, num_blocks=8, use_se=True)
model.load_state_dict(checkpoint["model"], strict=True)
model.eval()
board = torch.zeros(1, 18, 8, 8)
with torch.no_grad():
    policy, value = model(board)
    print(policy[0, 3104].item(), value.item())
    torch.onnx.export(model, board, "whisker-v1.onnx", input_names=["board"],
                      output_names=["policy", "value"], opset_version=18,
                      dynamo=True, external_data=False)
```

For a new checkpoint, give the export a new filename under `assets/models/whisker/`. Update the path, byte count and two reference outputs in `inference.js`, then refresh the displayed model size and validation metric. The current ONNX file has SHA-256 `86c7dbe17afb6e53866688eb58205c88ac22b1f71183878eca53e2248c80a030`.

</details>

### Whisker credits

The [original Whisker license](projects/whisker/WHISKER-LICENSE.txt) accompanies the adapted source. The [WintrChess](https://github.com/WintrCat/wintrchess) sounds and profile kings retain their [GPL-3.0 license](projects/whisker/assets/LICENSE). The board pieces are reformatted versions of [Colin M. L. Burnett’s chess pieces](https://commons.wikimedia.org/wiki/Category:SVG_chess_pieces) via react-chessboard 4.7.3, under [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/). The [chess 2.0.0](https://pypi.org/project/chess/2.0.0/) wheel includes the Python source and its license.

## Add a project

1. Copy a page in `projects/` and give it a short, lowercase filename with hyphens.
2. Update the title, description, heading, summary, tools, illustration and case study. Link to the public repository or a relevant résumé page if the code is private.
3. Copy an existing `article.project-card` in `index.html`. Update its title, description, tags, icon, link labels and destinations. The optional color class controls the accent gradient.
4. Keep paths relative. Use `projects/example.html` from the homepage and `../assets/images/example.svg` from the case study.
5. Check the card, source link and return link in both themes on a phone and a larger screen.
