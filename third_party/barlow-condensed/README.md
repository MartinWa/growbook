# Barlow Condensed

The self-hosted regular heading font is Barlow Condensed by Jeremy Tribby,
distributed under the SIL Open Font License 1.1. The unmodified license is in
[`LICENSE`](LICENSE); the font is in `static/fonts/barlow-condensed-regular.ttf`.

The interface loads `static/fonts/barlow-condensed-regular.woff2` first and keeps the TTF as
its fallback. The WOFF2 is a format-only re-encode of that same file — same glyph order, same
names, no subsetting and no outline changes — written with `fontTools` (`flavor = "woff2"`);
the CSS lists it first and `templates/base.html` preloads it. Changing the format makes it a
Modified Version under the license's definitions, and the license requires a Modified Version
to be distributed entirely under it, so the WOFF2 stays under the same SIL Open Font License
1.1 as the TTF and the [`LICENSE`](LICENSE) here covers both. The re-encode drops the `DSIG`
signature table and recomputes `head`; every remaining table holds the upstream font's data,
so the outlines, metrics and names are unchanged. The `fontTools` release used was not
recorded and a different one writes a different file, so the digest below describes this
artifact rather than a reproducible build.

Source: [Google Fonts, pinned revision](https://github.com/google/fonts/tree/5bb28733cec313b63fbd415b574b5ae35c8aa8b8/ofl/barlowcondensed).
The upstream file is `BarlowCondensed-Regular.ttf`; only its filename is changed.

Font SHA-256 (upstream TTF): `583cec5da3b84bc4dc7c9c72e2a565c94d34e431518b19d7e250b7830ad5f996`.
WOFF2 SHA-256: `d7bf5cdbbe16cd0af72ae7e17c1763b8a96a914771814643e106a5283b9a85a1`.
