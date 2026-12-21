# MVD brand

The approved artwork of the MegaVibe Dashboard (interface rule 46), chosen by the maintainer on
21-12-2026. MegaVibe style: a clean vector mark on a rounded tile, the MegaVibe gradient
(cyan, blue, magenta) and lime. Made for this project; no third-party artwork.

| File | Use |
|---|---|
| `mark-dark.svg`, `mark-light.svg` | the mark: a gauge with a gradient arc and a lime needle; favicons and small places |
| `app-icon-dark.svg`, `app-icon-light.svg` | the app icon: the gauge with three tiles below it; home screen, apple-touch, manifest |
| `icons/` | the full set made by the design system's `tools/app_icons.py`, with `manifest.webmanifest` and `head.html` |

The app serves a copy of `icons/` from `mvd/ui/static/icons/`; the manifest adds `id`,
`start_url` and `scope` (`/`) so the installed app covers all of MVD.

To remake `icons/`: render the dark SVGs to 1024 px PNG, then

```bash
python3 tools/app_icons.py app-icon-dark-1024.png brand/icons --name "MegaVibe Dashboard" \
  --short-name MVD --small mark-dark-1024.png --background "#05070f" --theme "#05070f" \
  --svg brand/mark-dark.svg --url-prefix /static/icons/
```

and copy the result to `mvd/ui/static/icons/`.
