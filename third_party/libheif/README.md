# libheif 1.23.7

Decoder-only shared-library input for the production Docker image. This is a
separately licensed LGPLv3 dependency, not Growbook application code.

- Source: <https://github.com/strukturag/libheif/releases/download/v1.23.7/libheif-1.23.7.tar.gz>
- SHA-256: `f7483e818503ea6224c8863e4a56ac02c7089021a98472c811c12aa19faf2475`
- Unmodified upstream license: [`COPYING`](COPYING).
- Build flags: repository `Dockerfile`, with libde265 decoding only, no external
  encoders/plugin loading, and no example programs.
- Corresponding source retained in the built image's `/opt/native/share/sources`.

Verify the actual built artifacts, their notices, and replacement/relink behavior
before binary publication.
