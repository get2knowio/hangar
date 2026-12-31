# Hangar brand

> *Vintage aviation meets modern engineering.*

**Direction.** Hangar should feel like a dependable instrument panel. Restrained, precise, and
trustworthy. Brass provides personality without overwhelming the operational information.

The identity is a serif **wordmark**, a **monogram** app icon and a seven-colour **palette**.
Everything here is the source for the app's favicon, top-bar lockup and colour tokens
(`frontend/public/`, `frontend/src/styles/tokens.css`) and for the README header.

## Palette

### Primary

| Name | Hex | RGB | Role |
|---|---|---|---|
| Deep ink | `#173039` | 23, 48, 57 | Signature brand colour. Primary text on light backgrounds, the top bar, the monogram tile. |
| Ivory | `#F7F6F1` | 247, 246, 241 | Light background. Text and the monogram letter on ink; the dark theme's foreground. |
| Muted brass | `#B48A50` | 180, 138, 80 | Secondary brand colour. Attention / warning accent, the monogram's bars, rules, focus rings. |
| Night flight | `#101F25` | 16, 31, 37 | Dark background. |

### Supporting

| Name | Hex | RGB | Role |
|---|---|---|---|
| Horizon teal | `#3A8E7E` | 58, 142, 126 | Good / pass / progress. |
| Slate blue | `#627E96` | 98, 126, 150 | Secondary / info. |
| Warm stone | `#C4BDB0` | 196, 189, 176 | Borders, tracks, muted surfaces — as a tint, never as text. |

In CSS these are `--brand-ink`, `--brand-ivory`, `--brand-brass`, `--brand-night`,
`--brand-teal`, `--brand-slate` and `--brand-stone`.

### Text shades

Teal, brass and slate are mid-tones: as text on Ivory or white none of them reaches 4.5:1 (see
below). Where one has to carry text, use its **text shade** — the same hue, mixed toward black
(light backgrounds) or white (dark backgrounds) only as far as 4.5:1 needs. Each was computed
against every surface it sits on in the app, its own tinted badge background included.

| Shade | Hex | For | Lowest ratio on its surfaces |
|---|---|---|---|
| Horizon teal, text shade | `#31776A` | light theme `--pass` | 4.59:1 (on Ivory) |
| Muted brass, text shade | `#85663B` | light theme `--warn` | 4.57:1 (on Ivory) |
| Slate blue, text shade | `#5A748A` | info text on light backgrounds (not used by the app yet) | 4.51:1 (on Ivory) |
| Horizon teal, lightened | `#5DA295` | dark theme `--pass` | 4.52:1 (on the dark hover) |
| Muted brass, lightened | `#B78F57` | dark theme `--warn` | 4.55:1 (on its dark badge tint) |
| Slate blue, lightened | `#8097AA` | info text on dark backgrounds (not used by the app yet) | 4.53:1 (on ink) |

White text on the light status shades — what the sidebar badges use — is 5.28:1 (teal) and
5.30:1 (brass).

### Contrast (WCAG 2.x)

| Pair | Ratio | Text (4.5:1) | Large text / UI (3:1) |
|---|---|---|---|
| Deep ink on Ivory | 12.78:1 | pass | pass |
| Deep ink on white | 13.83:1 | pass | pass |
| Ivory on Deep ink | 12.78:1 | pass | pass |
| Ivory on Night flight | 15.59:1 | pass | pass |
| Muted brass on Ivory | 2.90:1 | **fail** | **fail** |
| Muted brass on white | 3.14:1 | **fail** | pass |
| Muted brass on Deep ink | 4.41:1 | **fail** | pass |
| Muted brass on Night flight | 5.38:1 | pass | pass |
| Horizon teal on Ivory | 3.63:1 | **fail** | pass |
| Horizon teal on white | 3.92:1 | **fail** | pass |
| Horizon teal on Deep ink | 3.52:1 | **fail** | pass |
| Horizon teal on Night flight | 4.30:1 | **fail** | pass |
| Slate blue on Ivory | 3.93:1 | **fail** | pass |
| Slate blue on white | 4.25:1 | **fail** | pass |
| Slate blue on Deep ink | 3.26:1 | **fail** | pass |
| Slate blue on Night flight | 3.97:1 | **fail** | pass |
| Warm stone on Ivory | 1.72:1 | **fail** | **fail** |
| Warm stone on Deep ink | 7.41:1 | pass | pass |
| Warm stone on Night flight | 9.04:1 | pass | pass |

**The rules that follow.**

- Ink and Ivory carry all body text. Night flight is a background only.
- Brass, teal and slate are never text colours as they are; text takes the text shade above.
- Brass on Ivory fails even 3:1, so in the light theme it is decorative only (the monogram bars,
  the active-navigation rule) and the light focus ring stays ink. On ink and Night flight it
  clears 3:1, so the top bar and the dark theme use it as the keyboard focus ring.
- Warm stone is a tint for borders and tracks, never text on light backgrounds.

## In the app (token mapping)

`frontend/src/styles/tokens.css` maps the palette onto the existing theme tokens; layouts are
unchanged.

| Token | Light | Dark |
|---|---|---|
| `--bg` | Ivory | Night flight |
| `--surface` (cards) | white | `#142830` (Night flight toward ink) |
| `--fg` | Deep ink | Ivory |
| `--border` / `--border-2` | Warm stone, 35% / 20% over white | `#273D45` / `#1D2F37` |
| `--pass` | teal text shade `#31776A` | teal lightened `#5DA295` |
| `--warn` | brass text shade `#85663B` | brass lightened `#B78F57` |
| `--fail` | `#C2443F` (unchanged — the palette has no red) | `#F16963` |
| `--focus-ring` | Deep ink | Muted brass |
| Top bar | Deep ink, both themes; it takes the dark token set, so its text, status dots and focus ring are measured against ink | ← |

Slate blue has no token yet: the app has no info or link colour to give it. `--muted` and
`--unknown` keep their earlier contrast (the light `--muted` was already below 4.5:1 on its
background before the re-skin, and is unchanged).

## Marks

| File | What | Use |
|---|---|---|
| [`hangar-mark.svg`](hangar-mark.svg) | The monogram — a serif H on an ink tile, two brass bars in the lower counter (a fleet in its hangar). Hand-drawn paths, no font dependency; 512×512 viewBox, 22% corner radius. | App icon, avatars, anything 32 px and up. |
| [`hangar-mark-16.svg`](hangar-mark-16.svg) | The same mark redrawn on a 16-px grid: slab serifs, one-pixel crossbar and bars. | Favicons and anything under 32 px — the full mark's bars blur at that size. |
| `hangar-mark-{16,32,180,192,512}.png` | Renders of the above (16 from the 16-px drawing). | Where SVG is not accepted. |
| [`hangar-wordmark.png`](hangar-wordmark.png) | The supplied wordmark, ink on an ivory ground, 2146×733. | The master; print and slides on Ivory. |
| [`hangar-wordmark-transparent.png`](hangar-wordmark-transparent.png) | The wordmark with the ground made transparent (alpha from luminance distance, so the anti-aliasing survives). | Light backgrounds other than Ivory. |
| [`hangar-wordmark-on-dark.png`](hangar-wordmark-on-dark.png) | The same alpha in Ivory. | Deep ink, Night flight and other dark backgrounds. |

The wordmark's ink is the supplied artwork's own, `#0C2B2F` — a shade deeper than Deep ink.
The derived PNGs keep it rather than recolour the master.

## Usage

- **Mark or wordmark.** Use the wordmark where the name has to be read and there is width for
  it (README header, sign-in screen, docs). Use the mark where space is square or small
  (favicon, app icon, avatars). The two together — mark left, wordmark right, vertically
  centred — is the lockup in the app's top bar.
- **Minimum sizes.** Mark: 16 px, using `hangar-mark-16.svg` below 32 px. Wordmark: 16 px tall
  on screen (its hairline rule and crossbars disappear below that); 12 mm in print.
- **Clear space.** Keep at least the width of one stem of the H free on every side of the mark,
  and at least a quarter of the wordmark's height around the wordmark. The supplied master
  already carries that margin.
- **Don't** recolour, outline, stretch, rotate, add effects to, or re-typeset either mark; don't
  put the ink wordmark on a dark or busy background (use the Ivory cut), and don't set text in
  brass, teal, slate or stone as they are.
- **Accessible name.** Where a mark stands for the product in the UI, the images are decorative
  (`alt=""`) and the surrounding link or heading carries the name "Hangar".
