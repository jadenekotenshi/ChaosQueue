# Giving a show its own name, artwork and colors

Every show runs the same code. What makes it look different lives outside the code, so updating never overwrites it.

## Names
In `.env`:
```
SHOW_NAME=My Show          # the show's name, in page titles, emails and payment descriptions
BRAND_WORD=Radar           # ChaosQueue, ChaosVault, ChaosShield... become RadarQueue, RadarVault, RadarShield
```
`BRAND_WORD` is one word (letters and digits) and only changes the app's own wording, never what people submit.
The names of OBS scenes and sources made by the OBS setup tool stay as they are.

## Artwork
Make a folder called `branding` next to `docker-compose.yml` (git ignores it) and add `docker-compose.branding.yml` to
the compose files:
```
branding/
  favicon.ico
  theme.css                 colors, optional
  img/banner.jpg            wide picture across the top of the submit page, optional (.jpg or .png)
  img/logo.png              same file names as in app/static/img
  img/submit_a_song.png
  ...
```
- Use the **same file name and format** as the built-in picture. Anything you leave out keeps the built-in one.
- Keep roughly the same shape. Pages set the height, so a similar width-to-height ratio looks best. Twice the height
  shown is sharp enough: about 200 px for buttons and banners.
- The banner has no built-in version: without one, the submit page has none. About 1700 px wide is sharp enough; keep it
  under a few hundred KB, because everyone who submits downloads it.
- Still pictures only. Animated PNGs are refused, because nothing on these pages or on the stream may flash.
- The files must be readable by everyone: `chmod -R a+rX branding`.

## Colors
`branding/theme.css` is loaded after the normal styles on every page, including the overlay. Usually this is enough:
```
:root{--bg:#09050f;--card:#150c20;--acc:#c24dff;--glow:0 0 18px rgba(194,77,255,.55)}
```
Don't add animations or transitions.

Recreate the app after changing `.env`; restart it after changing files in `branding`. The log says how many of your
files are in use and names any it ignored. Browsers may show an old picture for a few hours.
