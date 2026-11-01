# Facebook cover photo

| File | Use |
|------|-----|
| `facebook-cover-de.png` | Cover photo for the Facebook Page (German) |
| `facebook-cover-en.png` | English version (the app screenshots stay German) |
| `cover.html` | Source of both images |
| `render.js` | Exports the HTML again as PNG |

## Size

The images are 1640 × 924 px (twice 820 × 462). According to common guides
(not checked against Meta's own help pages), Facebook shows the cover at
820 × 312 px on computers and 640 × 360 px on phones:

- **Phone:** the whole image is shown.
- **Computer:** only the middle band is shown (about 150 px are cut off at
  the top and bottom). All text and screenshots are inside that band.
  If Facebook crops it differently, use "Reposition" on the cover photo and
  drag it to the middle.
- The profile picture covers part of the bottom-left corner, so that area is
  left empty.

Upload the PNG: text and the logo stay sharper than in a JPG.

## Change the cover

1. Edit the text or layout in `cover.html`. Colours and fonts are the same as
   in `static/css/style.css`. The images come from `static/images/`.
2. Open `cover.html` in Chrome to check it (`cover.html?lang=en` for English).
3. Export it:
   - **Without installing anything:** in Chrome open DevTools → Toggle device
     toolbar, set the size to 1640 × 924 and choose "Capture screenshot" from
     the ⋮ menu.
   - **With Node.js:** `npm install playwright`, `npx playwright install chromium`,
     then `node render.js` in this folder. It saves both PNG files.
