Provider marks from [Lobe Icons](https://github.com/lobehub/lobe-icons), under the included MIT license:

- `codex.svg`: [OpenAI mark](https://github.com/lobehub/lobe-icons/blob/master/packages/static-svg/icons/openai.svg)
- `claude.svg`: [Claude mark](https://github.com/lobehub/lobe-icons/blob/master/packages/static-svg/icons/claude.svg)
- `agy.svg`: [Antigravity mark](https://github.com/lobehub/lobe-icons/blob/master/packages/static-svg/icons/antigravity.svg)

The PNGs are transparent, black, 128 × 128 renderings of the SVGs. They are bundled for offline use and rendered as macOS template images to follow the menu bar appearance. Brand marks belong to their respective owners.

To regenerate from the checked-in SVG files:

```sh
uv run --no-project --with cairosvg python - <<'PY'
from pathlib import Path
import cairosvg

for source in Path("switch_it_lib/assets/providers").glob("*.svg"):
    cairosvg.svg2png(url=str(source), write_to=str(source.with_suffix(".png")), output_width=128, output_height=128)
PY
```
