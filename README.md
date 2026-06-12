# lbrn2png

Convert LightBurn project files (`.lbrn2` ) to PNG images.

Faithfully reproduces the LightBurn preview:

- **Cut** layers → rendered as outlines (strokes)
- **Scan** layers → filled areas (engraving) with even-odd rule, so overlapping contours cancel each other out (inner shapes become transparent holes), preserving letter counters
- Supports groups, transforms, and Bezier curves

## Requirements

```
pip install -r requirements.txt
```

## Usage

```bash
python lbrn2png.py input.lbrn2 output.png
```

### Options

| Flag            | Default | Description                                                            |
| --------------- | ------- | ---------------------------------------------------------------------- |
| `--dpi`         | `12`    | Pixels per mm (render resolution)                                      |
| `--margin`      | `4`     | Margin around the drawing in mm                                        |
| `--supersample` | `2`     | Supersampling for antialiasing (`1` = fastest, `2–3` = smoother edges) |

### Examples

```bash
python lbrn2png.py design.lbrn2 output.png
```
