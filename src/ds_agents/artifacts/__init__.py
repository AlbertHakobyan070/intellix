"""Artifacts (docs/contracts/M1.md section 6; M1-D16, M1-D30): blobs, the alias registry and the store over both.

- `cas`: `BlobStore` (also what the run substrate needs for request and response bodies), `LocalCas` (write-once, atomic,
  verified on read), the blob errors, the source rules of `put_file` and `synced_folder`.
- `registry`: `parse_ref` and `identity` (section 6.1), `register` (forward-only binding, `artifact.registered`) and `resolve`
  over `core.artifacts`.
- `store`: `ArtifactStore`, `LocalStore` (CAS and lake) and `S3Store` (interface only, Stage 2).

- `numbers`, `publisher`: the T1 number floor and the publisher.

Every function that touches the database takes the caller's connection and runs inside the caller's (fenced) transaction;
nothing here opens a connection or commits, except `publisher.Publisher`, which opens its own connections (a claim/publish
connection per pass and a LISTEN connection in `serve`) and commits per run.
"""
