# Visuals

Every visual in the README is generated from a source file, in one theme
(`studio`: canvas `#EEEFF4`, ink `#232F3E`, highlight `#B7791F`). Change the
source, then render again.

| Asset                                                      | Source                                                                 | Made with                                                                               |
| ---------------------------------------------------------- | ---------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| [`demo.gif`](demo.gif), the terminal session               | [`demo.json`](demo.json)                                               | `cast-storyboard`, `cast-render` ([terminaltor](https://github.com/Paldom/terminaltor)) |
| [`../assets/how-it-works.png`](../assets/how-it-works.png) | [`../assets/how-it-works.spec.json`](../assets/how-it-works.spec.json) | `illustration-draw` ([diagram-skills](https://github.com/Paldom/diagram-skills))        |
| [`tutorial.gif`](tutorial.gif), the animated tour          | [`tutorial.storyboard.json`](tutorial.storyboard.json)                 | `storytelling-animation` (Remotion), `brand` set to the same palette                    |

The terminal session is mocked: nothing runs, and every line is brainkit's real
output, shortened. Render it with the theme's colours:

```bash
python3 <cast-storyboard>/scripts/storyboard_cast.py docs/demo/demo.json demo.cast
agg --theme EEEFF4,232F3E,232F3E,E8563F,2E7A3F,B7791F,2F5FA8,5B4AAE,2F5FA8,5B6472,5B6472,E8563F,2E7A3F,B7791F,2F5FA8,5B4AAE,2F5FA8,232F3E \
  --font-size 20 --fps-cap 24 --idle-time-limit 2 --last-frame-duration 3 demo.cast docs/demo/demo.gif
```

The tour contains the same terminal session: `cast-render`'s `render_clip.py`
renders `demo.json` as a 1920×1080 segment on the theme's background, cut in
before the closing scenes. The illustration spec compiles again at 1280×640 for
the repository's social preview.
