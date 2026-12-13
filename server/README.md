# ScanMyLib — api service

FastAPI server (Python 3.12) implementing `docs/API.md`: it receives scans from
the phone, drives the OCR sandbox over its Unix socket (`docs/OCR_SANDBOX.md`),
organizes the library on disk (`docs/ARCHITECTURE.md`) and serves the web UI
(`scanmylib/web/`, owned by the web UI), which its image builds. Security rules: `docs/SECURITY.md`.

Everything runs in Docker; nothing is installed on the host.

## Layout

| Files | Role |
|---|---|
| `config.py`, `version.py` | `SCANMYLIB_*` environment variables; the version the api reports, from the `VERSION` file beside the package |
| `application/catalog.py`, `adapters/sqlite/catalog.py`, `adapters/sqlite/database.py`, `adapters/sqlite/rows.py`, `domain/records.py` | the ports of the catalog of documents, pages and readings, and the SQLite state behind them (`/state/scanmylib.db`, WAL, each commit synced to the disk): its transactions, queries and changes, the queue of pages to read and of re-read requests, counted in each status and state, and its claims, which leave out the requests of a paused or canceled book re-read, the reading recorded with its files when a page is read or when an older library's OCR output is adopted, the journal of each page's readings, a line for each change of its current reading, the restore points of a book's pages and the re-reads of whole books, whose pages are re-read requests that name them, those that wait deleted once it is canceled, counted as pending or failed, those under way counted as running or paused, and the durations of their own readings, the duration and the size of the readings of an engine and of a book's current readings, its rows read into typed records, and the summary of a document's layout written as JSON; an older schema is upgraded in place at start, after a copy is saved as `scanmylib.db.v<N>.bak`, and a page that an older api queued to be read again, under the rotation of its current reading, goes back to its book as a read page, with a re-read request that waits, or that failed with the page's error |
| `application/database_copier.py`, `adapters/sqlite/database_copier.py` | the port of the database's copy of itself, and the SQLite copy behind it: one consistent snapshot, taken with `VACUUM INTO` while the api writes, cleaned of its web sessions in `scanmylib.db.copy-scratch` beside the database, then written whole at its target, so that neither a session nor a file of SQLite reaches the library |
| `application/library.py` | all mutations: documents, pages, OCR results; keeps the catalog and the files in sync |
| `application/reconciliation.py` | the store reconciled with the documents' folders at each start, in the background, before the OCR loop runs: the scans of a library written before the store adopted into it, and the OCR output of each of its pages as the page's first reading, with a line of its adoption in the page's journal, the scan and the current reading of each page published again where a folder lacks them, nothing sent to the trash, the folders of the store that no row names counted and left, and one line of the log that sums it up |
| `application/status.py` | the status of the OCR: its engine's, how many pages of its queue are in each status, how many re-read requests are in each state, and how many books' re-reads run and are paused |
| `application/document_readings.py` | how many pages of a document each engine read against the current one, how many of them a re-read of the book would read, and the read of the current engine, which the other readers of that engine share: unknown while the sandbox does not answer within three seconds or names no engine |
| `domain/ordering.py` | page numbers (arabic, roman, spreads), inference, duplicates, placement and reading order, positions for a manual order, coverage |
| `domain/documents.py` | a document's rules: what a new one takes, the lengths of its texts, the slug of its folder, the summary of its layout |
| `domain/pages.py` | a page's rules: its key, the range of its numbers and of its seq, its OCR attempts, whether the OCR loop's claim on it is still current, and the summary of its OCR, the orientation the sandbox detects, and the rotation and the moment that the OCR output of an older library is recorded under |
| `domain/rereads.py` | a re-read request's rules: which page is re-read rather than queued for its reading, whether a reading of the OCR loop updates its document, when a request is made again, and how an attempt at a re-read ends |
| `domain/document_rereads.py` | the re-read of a book's rules: which of its pages it reads, the read pages whose current reading another engine made, with the identities they leave, and the kept pages it leaves out unless they are included; its record, its state, running, paused, finished or canceled, derived from its moments and its pending requests, never stored, and its progress, the pages launched less those pending, its failed pages counted apart, with its time left |
| `domain/reread_estimates.py` | a re-read's estimates: the seconds a page takes, the median of the durations of the readings the current engine made, and the disk space a re-read adds, the mean size of those readings' files times the pages, both known from three readings, the space taken before then from the pages' current readings; and a running re-read's time left, from the seconds a page that its launch estimated, then from the median of its own readings once it landed three |
| `domain/restore_points.py` | a restore point's rules: the state of every page of a book that it saves, whatever its status, its current reading, rotation, manual number, exclusion, position and kept state |
| `domain/reading_journal.py` | the journal of a page's readings: the causes of a change of its current reading, its lines, and the choice of the cause of a reading that the OCR loop brings |
| `domain/readings.py` | a reading's rules: its id, the identity of the engine that made it and the page numbers it detected, as its OCR result declares them, cleaned, how many pages of a document each identity read and which are stale against the current engine's, whether the store still keeps its files as they were recorded, and, for the OCR output of an older library, whether it is whole and which folder of the store already holds it |
| `domain/assemble.py`, `application/publisher.py` | `document.md`, with the text of each page as the store keeps it, `document.json`, `INDEX.md`, `library.json`; the names that the pages of a document lost in its folder, put back before the document is written; the sections and page Markdown of a document's preview |
| `domain/text.py` | user-entered text, the shape of an id, slugs, collation |
| `domain/timestamps.py` | moments written as text, in the API and in the names of keys and folders |
| `domain/database_copy_schedule.py` | the schedule of the checks for a copy of the database: the wait before the next check, one interval after the start of the one before, or none when a check outlasted it, and the five minutes within which a change reaches a copy while a check takes less than what the interval leaves of them |
| `domain/web_sessions.py` | a web session's rules: how long it lasts |
| `domain/database_copies.py`, `application/database_copies.py` | the copies of the database in the library: a check every four minutes, timed from the start of the one before on the event loop's own time, which a clock set back never moves, a copy at the first check and after each write since the last copy, so that a change reaches a copy within five minutes while a check, its copy and its retention included, takes under a minute, a longer check logged as a warning, a failed copy logged and tried again at the next check, after each copy kept, every other copy removed but the newest of each of the seven days before its day, a failed removal logged on its own, the others going on, and tried again after the next copy, and a last copy at the stop, which the log names, or says the database unchanged since the copy before |
| `application/earlier_database_copies.py` | when the api starts without a database, the copies of an earlier one set aside before the new one is created, a failure of which stops the start |
| `application/clock.py`, `adapters/system_clock.py` | the clock the application reads, and the wall clock behind it, in the container's `TZ` |
| `application/library_files.py`, `adapters/filesystem/library_files.py` | the ports of the library's files, and the library folder behind them: atomic writes, each scan and each file of a page's reading published as a hard link to the store's file, the Markdown last, the names of a page's scan and of its reading that a document's folder lost, put back as hard links to the store's files, `.trash/`, where a deleted page or document goes with the folder that the store keeps for it, safe file resolution |
| `application/store.py`, `adapters/filesystem/store.py` | the ports of the store, and `.store/` behind them, inside the library: the scan and every reading of each page under the ids of its document and its page, a reading in a folder of its own, read-only, never overwritten, the adoption of a scan and of an OCR output that an older library holds, as second names of their files, the Markdown of a reading read for `document.md`, the guard that finds a page whose scan or reading the store lacks or keeps under another size than the one recorded, and the check, before the database opens, that the library's filesystem makes hard links |
| `application/database_copy_folder.py`, `application/database_copy_set_aside.py`, `adapters/filesystem/database_copy_folder.py` | the ports of the folder of the database's copies and of the set-aside of an earlier database's copies, and `.database-copies/` behind them, beside `.store/` in the library: a copy named by its moment in UTC, to the second (`scanmylib-20261210T031500Z.db`), first written at `unfinished-copy.partial`, then synced, renamed and its name synced, and removed by its moment; only regular files of that exact form are copies, and a symbolic link or a file at the folder's name fails every operation but the set-aside, which finds no copy there; the folder made with the first copy, and the library's root synced with each copy kept, whether or not that copy made the folder; the set-aside first finishes each `earlier-<moment>.pending/` that a failed start left, then moves the copies of the folder's top level into `earlier-<moment>.pending/`, syncs it and the folder of the copies, renames it `earlier-<moment>/` and syncs the folder of the copies again, which it syncs even with no copy left to move, and never opens a finished `earlier-<moment>/` |
| `adapters/filesystem/directory_sync.py` | the sync of a directory, after which the names it gained survive a power loss; a filesystem that cannot sync one gets a warning |
| `application/thumbnails.py`, `adapters/filesystem/thumbnails.py` | the port of the pages' thumbnails, and their cache behind it in the state directory's `thumbs/` |
| `adapters/http_api/preview.py` | Markdown → allowlisted HTML, rendered one at a time in a worker thread; the second pass of a comparison of readings, which keeps only what the first pass and the comparison's marks write |
| `application/document_rereads.py` | the re-read of a book's stale pages: its preview, with the time and the disk space of the pages it takes and of the kept pages it leaves out, refused while the engine is unknown; its launch, refused while the engine is unknown or not the one the owner saw, while a re-read of the book is under way, or with nothing to re-read, and otherwise, in one transaction, a restore point of every page and a re-read request of each page it takes, a pending one joining it as it is, with the seconds a page it estimated; its pause, its resume, which wakes the OCR loop, and its cancel, which deletes its requests that wait, each refused while no re-read of the book is under way, or another one than the re-read named; and the progress of the book's latest re-read while it is under way |
| `application/page_readings.py` | the readings of a page: each with whether it is current, imported, and made at the page's rotation; the text and the illustrations of any of them, and the texts of one of them and of the current one, to compare |
| `domain/text_differences.py`, `adapters/http_api/reading_comparison.py` | the comparison of a reading with the page's current one: the words that each text lacks, in runs, a long run shortened to its first words, at a cost bounded by a word bound and a budget charged as the diff runs; the HTML of each text read into words and written again with its marks, between the two passes of the sanitizer |
| `adapters/pillow_images.py`, `application/scan_images.py` | Pillow: upload checks, thumbnails, image sent to the sandbox, re-encoded illustrations; the ports through which the application handles them, and their errors |
| `application/ocr_engine.py`, `adapters/ocr_sandbox/` | the OCR ports, with a page's output, its errors and the engine's status; the sandbox behind them: its client, the validation of its responses, untrusted OCR Markdown → safe Markdown, and the engine that times a page's reading and validates its `/health` |
| `application/ocr_loop.py` | the single OCR loop |
| `adapters/filesystem/token_file.py` | the API token: `SCANMYLIB_TOKEN`, else the state directory's `token`, generated on first start, readable by its owner only |
| `adapters/filesystem/published_apk.py` | the published APK's metadata, which `/api/health` relays |
| `adapters/zip_archives.py`, `adapters/qr_codes.py` | a document's zip archive, streamed; the pairing QR codes, as SVG |
| `application/access.py`, `application/web_sessions.py`, `adapters/sqlite/web_sessions.py` | who may use the api: the token, compared in constant time, and the web sessions opened with it, which end on logout, after a year, or when the token changes; the port of the web sessions, and their table in the SQLite state, which holds the hash of each session's id, never the id |
| `adapters/http_api/authentication.py`, `adapters/http_api/middleware.py` | the credential of a request: the bearer token, or the session cookie with the CSRF header on a change; security headers, body limits |
| `adapters/http_api/document_rereads.py` | the routes of a book's re-read: its preview, its launch, its pause, its resume and its cancel |
| `adapters/http_api/documents.py`, `adapters/http_api/pages.py`, `adapters/http_api/system.py`, `adapters/http_api/web.py`, `adapters/http_api/schemas.py`, `adapters/http_api/serializers.py`, `adapters/http_api/dependencies.py` | HTTP routes, their request bodies and JSON, and the services and settings they share |
| `adapters/http_api/static_files.py` | the web UI's static files: those of `assets/`, named by a hash of their content, cached for a year as immutable |
| `adapters/http_api/error_answers.py`, `adapters/http_api/fastapi_application.py` | the answers to errors: a domain error as its status, an invalid request without the input it holds; the FastAPI application: its routes, its static files and its middlewares, in their order, without generated documentation |
| `devtools/fake_ocr.py` | fake sandbox for tests and UI development |

## Build and test

```sh
cd server
docker build --target test -t scanmylib-dev-api:test .
docker run --rm --name scanmylib-dev-pytest --network none --read-only --tmpfs /tmp scanmylib-dev-api:test
```

The test suite runs the real app against the fake sandbox over a real Unix socket.
Pass pytest options after the image name, e.g. `... scanmylib-dev-api:test python -m pytest -k sanitize -x`.

The runtime image (default target) is built by docker compose (`scripts/dev.sh build api`
in a worktree, `scripts/deploy.sh` in production), which also
passes the repository root as the build context `project`: the image gets the
repository's `VERSION`, the version the api reports (`scanmylib/version.py`). `scripts/dev.sh`
passes the version of a development build instead, derived from git (build argument
`DEV_VERSION`, `scripts/lib/version.py`). A plain `docker build` of this directory reports
`unknown`.

The image builds the web UI from its TypeScript sources in stages of its own (`web-tools`,
`web-build`), with Node and pnpm, and keeps only what the build writes: the entry page and
`static/`, in place of `scanmylib/web/`. No Node, no package and no source of the UI reaches
the runtime image.

Dependencies are pinned with hashes in `requirements.lock` / `requirements-test.lock`,
generated from `pyproject.toml` in a throwaway container:

```sh
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work python:3.12-slim-trixie sh -c '
  pip install --quiet --target /tmp/uv uv==0.13.0 && for extra in "" test; do
    /tmp/uv/bin/uv pip compile pyproject.toml ${extra:+--extra $extra} --generate-hashes --python-version 3.12 \
      --python-platform x86_64-manylinux_2_36 --no-header --annotation-style line \
      -o requirements${extra:+-$extra}.lock; done'
```

## Configuration

| Variable | Default | |
|---|---|---|
| `SCANMYLIB_LIBRARY_DIR` | `/library` | the organized library |
| `SCANMYLIB_LIBRARY_HOST_PATH` | library dir | host path shown in the UI |
| `SCANMYLIB_STATE_DIR` | `/state` | database, `token`, `thumbs/` |
| `SCANMYLIB_OCR_SOCKET` | `/run/scanmylib/ocr.sock` | sandbox socket |
| `SCANMYLIB_PUBLIC_URL` | request origin | URL the phone uses (pairing QR code) |
| `SCANMYLIB_APK_PATH` | `/app-dist/scanmylib.apk` | served at `/download/scanmylib.apk` |
| `SCANMYLIB_TOKEN` | generated in `/state/token` | fixed token (development) |
| `SCANMYLIB_WEB_DIR` | `scanmylib/web` in the image | the built web UI (`index.html`, `static/`), as `scanmylib/web/build.ts` writes it |
| `SCANMYLIB_OCR_MAX_SIDE` | `4096` | longest side of the image sent to the sandbox |
| `SCANMYLIB_OCR_TIMEOUT_S` | `900` | timeout of one `/v1/parse` call |
| `SCANMYLIB_ASSEMBLE_DELAY_S` | `2` | quiet time before `document.md` / `INDEX.md` are rewritten |
| `SCANMYLIB_HOST`, `SCANMYLIB_PORT` | `0.0.0.0`, `8765` | listening address |

Time stamps use the container's `TZ` (compose sets `UTC` by default).

## Fake OCR sandbox (development and tests)

`python -m scanmylib.devtools.fake_ocr` implements the sandbox protocol with the
standard library only: no model, no GPU, canned English Markdown with one
generated illustration per page. It is part of the api image.

```text
--socket PATH      Unix socket to create (default /run/scanmylib/ocr.sock)
--delay S          seconds spent per page (default 0.5)
--load-delay S     simulated engine start on first use (default 2)
--model NAME       model of the reading identity it declares (default FakeOCR)
--pipeline-version VERSION
                   pipeline version of the reading identity (default 0)
--text-revision N  revision of its text (default 0): above 0, one word changes
                   and a paragraph is added
--evil             return hostile markup (to see the sanitizer at work)
--fail-parses      answer every parse with a processing failure, the engine ready
--check            health probe: exit 0 if a sandbox answers on --socket
```

Its health and its pages declare one reading identity, `fake-ocr` (name), the
model and the pipeline version, as the real sandbox does: give it another model
to read pages as a second engine would.

Its text does not change with its identity or the reading parameters: only
`--text-revision` changes it. Above 0, one word of its paragraph changes and a
paragraph of about 400 characters is added, so that two readings of a page
differ, as a comparison of a page's readings shows them.

With `--fail-parses`, it stands for an engine that fails every page: each parse
answers `500 processing_failed` once its delay has passed, while its health
reports the engine ready. The api retries such a page, then reports it failed.

Like the real sandbox, it never replaces a socket that something answers on
(only a stale one), and it refuses to start when `SCANMYLIB_PROJECT` is the
production project (`scanmylib`; compose sets it from `COMPOSE_PROJECT_NAME`):
production's library only ever gets the real OCR's results.

The page number it "finds" is derived from the image size, so you can choose it:
**N = image height mod 1000** (none when 0), and **image width mod 10** selects a
variant: `1` two-page spread (N–N+1), `2` roman numeral (front matter),
`3` number in the running header, `4` no number, other: plain number N.
A 1200×1042 JPEG is page 42, a 1201×1042 one is the spread 42–43,
a 1202×1012 one is page xii.

### Running the api against it (e.g. for web UI work)

The development stack of a worktree runs the api with this fake sandbox, as the
compose service `ocr-fake`: `scripts/dev-env.sh`, then `scripts/dev.sh up`
(`http://localhost:8770`, see `AGENTS.md`).

To read pages under a second reading identity there, run the fake as a one-off
container of the same service, with its settings and its isolation, in place of
the default one, with a revised text so that a page read again by it differs
from its first reading:

```sh
scripts/dev.sh compose stop ocr-fake
scripts/dev.sh compose run -d --rm ocr-fake \
  python -m scanmylib.devtools.fake_ocr --delay 0.5 --model FakeOCR-2 --pipeline-version 1 --text-revision 1
```

To see a re-read fail, kill the fake that runs, then run a one-off that fails
every page under a second identity: a page read by the default one and read
again keeps its text, and the api reports its re-read failed.

```sh
scripts/dev.sh compose kill ocr-fake
scripts/dev.sh compose run -d --rm ocr-fake \
  python -m scanmylib.devtools.fake_ocr --delay 0.5 --model FakeOCR-2 --pipeline-version 1 --fail-parses
```

To go back to the default identity, kill it, then start the stack again:

```sh
scripts/dev.sh compose kill ocr-fake
scripts/dev.sh up
```

Only `kill` reaches the one-off container: `compose stop ocr-fake` and
`scripts/dev.sh down` leave it running, and `scripts/dev.sh up` then fails to
start the default fake, which refuses a socket that something answers on. A
stopped one-off that remains is removed by
`scripts/dev.sh compose down --remove-orphans`.

For quick web UI iterations, two standalone containers can share a socket
directory instead of the development stack; use your own names, port and
directories, never production's (`scanmylib-api:latest`, port 8765, production's
`DATA_DIR`).

```sh
DEV=/data/USER/scanmylib-dev/webui; mkdir -p $DEV/run $DEV/library $DEV/state
docker build -t scanmylib-webui:latest server/

docker run -d --name webui-fakeocr --network none --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true --user 1000:1000 \
  -v $DEV/run:/run/scanmylib \
  scanmylib-webui:latest python -m scanmylib.devtools.fake_ocr --delay 1

docker run -d --name webui-api --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true --user 1000:1000 \
  -p 127.0.0.1:8780:8765 \
  -v $DEV/library:/library -v $DEV/state:/state -v $DEV/run:/run/scanmylib \
  -e SCANMYLIB_TOKEN=dev-token -e SCANMYLIB_PUBLIC_URL=http://127.0.0.1:8780 \
  scanmylib-webui:latest
```

The api serves the web UI that its image built from the worktree's sources: build the image
again to see a UI change. To serve another build, mount its directory and name it in
`SCANMYLIB_WEB_DIR` (`-v $DEV/web:/web:ro -e SCANMYLIB_WEB_DIR=/web`); this exports the one of
an image:

```sh
container=$(docker create scanmylib-webui:latest) \
  && docker cp "$container:/app/scanmylib/web" $DEV/web; docker rm "$container"
```

Some data:

```sh
T='Authorization: Bearer dev-token'; U=http://127.0.0.1:8780
DOC=$(cat /proc/sys/kernel/random/uuid)
curl -sX PUT -H "$T" -H 'Content-Type: application/json' \
  -d '{"title":"Example Book","author":"Jane Doe","kind":"book"}' $U/api/documents/$DOC
curl -s -H "$T" -F file=@page.jpg -F page_id=$(cat /proc/sys/kernel/random/uuid) \
  -F session_id=$(cat /proc/sys/kernel/random/uuid) -F seq=0 $U/api/documents/$DOC/pages
```

## Notes for the clients

- Authentication: `Authorization: Bearer <token>`, or the `scanmylib_session`
  cookie from `POST /api/session`; with the cookie, `POST`/`PUT`/`PATCH`/`DELETE`
  need `X-ScanMyLib: 1` (403 otherwise).
- CSP: `default-src 'self'; img-src 'self' data: blob:; object-src 'none';
  base-uri 'none'; form-action 'self'; frame-ancestors 'none'` — no inline
  script or style; scripts and stylesheets must be files under `/static/`.
- `GET /api/documents/{id}/html` returns the pages in reading order:
  `<h1>` title, then `<section class="page" data-key="…"><p class="page-marker" data-label="42">Page 42</p>…</section>`
  (`data-label=""` and "Unnumbered page" for a page without number), gaps as
  `<p class="missing-pages" data-range="13–44">Missing pages: 13–44</p>` ("Missing page: 13" for one page),
  unnumbered pages after `<h2 class="unnumbered">Unnumbered pages</h2>`. These texts are English: the web UI
  shows them in its own words and in the user's language, from the classes and data attributes. Images point to
  `/api/documents/{id}/files/images/…` (authenticated, same origin).
  The Markdown of a page longer than 128 KiB (no real OCR page comes close) is
  previewed as escaped text, `<pre class="markdown-source">…</pre>`.
- Thumbnails show the page as it is OCRed (EXIF orientation and `rotation` applied);
  `/api/pages/{id}/image` is the original file. `rotation` is clockwise.
- `document.md` lists only `done`, non-excluded, non-duplicate pages;
  reprocessing a page that is not read, or turning a page, removes it from
  `document.md` until its new result arrives, while a read page that is read
  again keeps its text there until its new reading replaces it.
