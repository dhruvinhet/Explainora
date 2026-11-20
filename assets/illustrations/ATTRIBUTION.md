# Illustration and map assets — licences and attribution

Built offline by `scripts/build_illustration_library.py`; nothing is fetched at runtime.

| File | Source | Licence | Credit |
|---|---|---|---|
| `library.json.gz` (artwork) | Fluent Emoji (flat style), via npm `@iconify-json/fluent-emoji-flat` 1.2.6 — https://github.com/microsoft/fluentui-emoji | MIT | © Microsoft Corporation |
| `library.json.gz` (keywords/tags) | npm `emojibase-data` 18.0.0 — https://emojibase.dev | MIT | © 2017-2019 Miles Johnson |
| `world.json.gz` | npm `@svg-maps/world` 2.0.0 — https://github.com/VictorCazanave/svg-maps (based on MapSVG) | CC BY 4.0 | Map data by Victor Cazanave / svg-maps, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Modified: paths simplified (Ramer–Douglas–Peucker) and repackaged as JSON. |
| `extras.json` | Drawn for this project in the Fluent flat style | Same licence as this repository | Explainora |

Asset choices are made deterministically by `illustration_library.resolve()` (keyword/synonym index, no model calls).
Videos that show a map view should keep the credit line above in the product's About/credits page.

## MIT licence text (Fluent Emoji, emojibase)

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of
the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
