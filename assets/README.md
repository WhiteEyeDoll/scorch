# Logo and colours

| File                                                           | Use                                       |
| -------------------------------------------------------------- | ----------------------------------------- |
| [`scorch.svg`](scorch.svg)                                     | The logo, in colour                       |
| [`scorch-monochrome.svg`](scorch-monochrome.svg)               | Dark artwork for light backgrounds        |
| [`scorch-monochrome-light.svg`](scorch-monochrome-light.svg)   | Light artwork for dark backgrounds        |

Keep the flame and panel shapes identical across the three. Only `scorch.svg` ships, in the source archive, because the README shows it; the wheel holds no images.

## Palette

The README badges use the logo's palette, and the dark terminal palette in [`theme.py`](../src/scorch/cli/theme.py) starts from it, adjusted for readability:

| Colour       | Hex       | Used for                                      |
| ------------ | --------- | --------------------------------------------- |
| Flame orange | `#ed822e` | Wordmark; base of the colour for changes      |
| Ochre        | `#bea04b` | Progress bar's pulse and licence badge        |
| Light steel  | `#939fa1` | Base of the lighter text tones; badge icon    |
| Dark steel   | `#66767c` | Base of frames and tracks; status badge       |
| Charcoal     | `#29373d` | Badge labels                                  |

## Terminal styles

Table output has three palettes, chosen as [colours](../docs/cli.md#colours) describes: `DARK` and `LIGHT` for a dark or a light background, and `NEUTRAL`, which keeps text in the terminal's own colours, for a background Scorch does not know. Each gives the same roles; their looks in `DARK`:

| Role           | Look                | Used for                                                    |
| -------------- | ------------------- | ----------------------------------------------------------- |
| `header`       | Bold ice blue       | Section headings                                            |
| `table_header` | Bold neutral silver | Column labels                                               |
| `body`         | Armour white        | Names and message text                                      |
| `label`        | Light steel         | Plan field labels                                           |
| `muted`        | Neutral grey        | Secondary IDs, timestamps, timings, empty states, zeros     |
| `number`       | Bold warm ochre     | Nonzero counts, right-aligned                               |
| `emphasis`     | Bold visor cyan     | The identity and scope values that matter most              |

In `DARK`, read-only plans use blue, changes orange, and warnings and rate-limit waits amber; success is green and failures coral. Muted text is a fixed grey in `DARK` and `LIGHT`, and the terminal's dim attribute only in `NEUTRAL`. `tests/cli/rendering/test_theme.py` checks the contrast of `DARK` and `LIGHT` on three backgrounds of their kind each, in truecolour and 256 colours: at least 4.5:1 for text, 7:1 for body text, and 3:1 for frames and the progress bar. No test covers every terminal theme, which is why [`--theme` and `--no-colour`](../docs/cli.md#root-options) exist. JSON is never styled.
