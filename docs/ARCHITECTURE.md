# ScanMyLib — architecture

Scan multi-page documents and (parts of) books with an Android phone, in any
order and over many sessions; OCR them on the PC's NVIDIA GPU inside a sandbox;
organize the results on disk as Markdown + illustrations that AI agents can read.

```
 Android app ──HTTP (LAN, bearer token)──▶  api container  ──HTTP over Unix socket──▶  ocr container (sandbox)
 (ML Kit scanner,                           (FastAPI, our code)                          network_mode: none, GPU only
  offline upload queue)                      ├─ SQLite state  (/state)                    ├─ supervisor (stdlib HTTP on UDS)
                                             ├─ library files (/library)                  ├─ vLLM server (127.0.0.1 inside)
 Web UI (PC or phone browser) ──────────────▶└─ web UI, built (hashed files)              └─ PaddleOCR-VL pipeline worker
```

## Components

| Component | Where | Trust | Network | Sees |
|---|---|---|---|---|
| `ocr` (sandbox) | `ocr/` → image `scanmylib-ocr` (its runtime target: no uv, no pip) | **untrusted** (Paddle, vLLM, model code) | **none** (only `lo`) | `/opt/sandbox` (ro: venvs+models), `/run/scanmylib` (socket), `/var/cache/ocr` (rw cache), tmpfs `/tmp` |
| `ocr-setup` | `ocr/` → image `scanmylib-ocr-setup` (its setup target: the same base, with uv and the installer), profile `setup` | untrusted | yes (downloads only) | only `/opt/sandbox` (rw: `SANDBOX_SETUP_DIR`, set in production's `.env` only, or `SANDBOX_DIR.new` through the temporary copy of `.env` of `scripts/deploy.sh --new-sandbox`) |
| `api` | `server/` → image `scanmylib-api` (its runtime target, which serves the web UI that its Node stages build, and holds no Node) | ours | LAN (published port) | `/library`, `/state`, `/run/scanmylib`, `/app-dist` (ro) |
| `ocr-fake` (development only) | api image, profile `fake-ocr`: canned results instead of `ocr`; refuses the production project and a socket that a sandbox serves | ours | **none** | `/run/scanmylib` (socket), tmpfs `/tmp` |
| Android app | `android/` | ours | LAN | its own app storage |
| APK builder | throwaway `eclipse-temurin` container | Google/Gradle toolchain (checksums verified) | yes (build only) | `android/`, `VERSION` (ro), SDK/Gradle caches under `ANDROID_DIR` (the development stack has its own) |
| APK signer | second throwaway container | ours | **none** | unsigned APK, build-tools (ro; it runs copies of `zipalign` and `apksigner` checked against pinned SHA-256, and signs only the variant's application id and versionCode), the signing key `ANDROID_KEYSTORE_DIR` (ro; the build never sees it); it writes the published APK and its metadata, `scanmylib.json` |

Nothing is installed on the host itself. Host paths are configured in `.env` (a strict `KEY=VALUE` format that every
script checks, `scripts/lib/stack.py`), which also names the stack (`COMPOSE_PROJECT_NAME`, `IMAGE_PREFIX`: `scanmylib`
in production, written by `scripts/setup.sh`; a worktree's development stack is `scanmylib-dev`, written by
`scripts/dev-env.sh`, see `AGENTS.md`):

- `DATA_DIR` (e.g. `/data/USER/scanmylib`) → `run/` (Unix socket), `ocr-cache/`, `state/` (api DB, token, thumbnails), `app/` (built APK and its metadata `scanmylib.json`, relayed by `/api/health`), `backups/` (state copies made by `scripts/deploy.sh`), `logs/`.
- `SANDBOX_DIR` (e.g. `DATA_DIR/sandbox`) → the OCR venvs and models, mounted read-only; `SANDBOX_SETUP_DIR` (production only, the same directory) is where `ocr-setup` writes them at the first installation. `scripts/deploy.sh --new-sandbox` installs a new one in `SANDBOX_DIR.new`, then renames the running one `SANDBOX_DIR.replaced-<time>`, kept for a rollback, and the new one `SANDBOX_DIR`.
- `ANDROID_DIR` (e.g. `DATA_DIR/android`) → Android SDK, Gradle caches, signing key (`keystore/`, or `ANDROID_KEYSTORE_DIR`: the development stack uses production's key, read-only, with its own toolchain).
- `LIBRARY_DIR` (e.g. `~/Documents/ScanMyLib`) → the organized library (pure content, see below).

Every path variable is required by `compose.yaml` (`${VAR:?}`): a `.env` without one makes docker compose stop instead
of mounting a host directory such as `/run`. In a worktree, `scripts/dev.sh` checks what docker compose resolves for
the stack before running it, and refuses any project, image, port or host path that production owns, any host path
outside the stack's own `DATA_DIR` (production's models and signing key excepted, read-only) and any service setting
outside an allowlist (`scripts/lib/stack.py`). In production's checkout, `scripts/prod.sh compose ...` runs docker
compose with production's `.env` only.

## Security model (summary — details in `docs/SECURITY.md`)

- The sandbox has **no network interface** besides loopback, a **read-only root FS**, **no capabilities**, `no-new-privileges`, runs as the user's uid but **sees no host file** except the dirs listed above. It cannot read secrets, cannot exfiltrate, cannot persist outside its cache dir.
- Packages and model weights are downloaded **once** by `ocr-setup` (network, but it only sees the sandbox dir, `SANDBOX_SETUP_DIR`), pinned by version / Hugging Face commit; no Paddle code ever runs with network access.
- Everything coming out of the sandbox is **untrusted data**: the api validates sizes, re-encodes images with Pillow, sanitizes image names and HTML in Markdown, renders previews through an allowlist sanitizer, and serves the web UI with a strict CSP.
- The api requires a random bearer token (shown as a QR code for pairing). The web UI exchanges it for an HttpOnly SameSite=Strict cookie.

## Data flow of one page

1. The phone captures pages from one of three sources: the ML Kit document scanner (auto-crop; retouching level set in the app: none / filters / full), the app's own camera (CameraX, one tap per page, original full-resolution JPEG, no processing), or photos imported from the gallery (system photo picker, ordered by EXIF capture time, uploaded untouched). Each page gets a client UUID (`page_id`), a `session_id` (one per scanner launch), a `seq` (order in the session), `captured_at`, and optionally a `page_number_hint`.
2. Pages are stored in the app's private storage and uploaded by a WorkManager job when the PC is reachable (offline-first; retries with backoff; idempotent on `page_id`).
3. The api writes the original into its store, at `.store/<document id>/<page id>/scan.<ext>`, read-only and synced to the disk, publishes it in `<doc>/scans/` as a hard link to that file, makes a thumbnail, then inserts a `queued` page row with the hash and the size of the scan: a row never names a file that is not there. The store never overwrites a file: a scan sent again keeps the file the store holds, and where the store holds another scan under the page's id, for a page that no row names, as a page deleted while an earlier release ran on the library and then sent again by the phone, the page's whole store folder moves to the trash first, as a deleted page's does (`.trash/<slug>-<timestamp>-page-<key>/store/<document id>/<page id>/`), and the scan is then written. The row's commit is synced to the disk too (SQLite's `synchronous = FULL`), so that a page whose receipt the phone got, and which the phone will not send again, survives a power loss.
4. The api's single OCR loop sends the image (EXIF-transposed, rotated if requested, re-encoded, metadata stripped) to the sandbox over the Unix socket. The sandbox lazily starts vLLM + the pipeline worker on first use and unloads them (freeing VRAM) after `OCR_IDLE_UNLOAD_S` of inactivity.
5. The api validates the result and keeps it as a reading of the page: it writes its files into the store, in a folder of their own, `.store/<document id>/<page id>/readings/<reading id>/`, read-only and synced to the disk, the Markdown last; publishes each in the document's folder as a hard link to the store's file (`images/<key>_<n>.jpg` and `ocr/<key>.json`, then, once it has removed the page's names that the reading lacks, such as an illustration it does not have, `pages/<key>.md`, last); then records, in one transaction, the reading with the hash and the size of each file, the name, the model and the pipeline version that the result declares of its engine, the rotation, the settings the api asked the engine for (whether to flatten a curved page, whether to detect the page's orientation, which it asks only of a page the user has not turned, and the longest side, in pixels, to which it scaled the image down), the detected page numbers and the summary, makes it the page's current reading, and appends a line to the page's journal, the `reading_changes` table: the reading the page left, none for a first reading, the reading it took, the moment, and the cause, `first_reading`, or `rotation` for a page that a change of its rotation queued again. A page's journal goes with the page when it is deleted. A row never names a reading that was not published. Reading a page again adds a reading and removes none: a name of the page that is a hard link to a file of the page's store folder, as an earlier reading's is, is replaced at once or removed without the trash, since the store keeps that file, and anything else found at one of the page's names, a copy of the same content and a symbolic link included, moves to the trash first, to one folder for the publication. On a page that has a current reading, the Markdown's name goes from that reading's file to the new one's at once, so that the page shows a text at every moment. On a page that has none, the api first takes away the Markdown found at the name, as a result dropped because the page changed meanwhile leaves one, so that the Markdown's presence means that the page's output is one whole reading. When the publication or that transaction fails on a page that has a reading, the api publishes that reading again before it reports the failure, so that the document's folder shows the reading the row names; it does not when the completion is canceled, as at a shutdown, since the canceled publication may still be writing, and for the same reason no assembly puts a name back in that document until the api stops. The folder of a failed attempt stays in the store, where no row names it, and so does that of a result dropped because the page changed meanwhile, whose files stay at the page's names until the next assembly of the document gives those names back to the page's current reading, or the page's next reading replaces them. The api then re-assembles the document: it puts back the names that the document's pages lost in its folder, then writes `document.md` and `document.json`, with the text of each page as the store keeps it, the Markdown of the page's current reading, and the library index (`INDEX.md`, `library.json`).
6. A read page that is asked to be read again stays read: it keeps its status, its current reading, its text in `document.md` and its place in its document, whose numbers, coverage and last update stay as they are, while a request of its own, a row of the `rereads` table, waits, is read, or fails. The OCR loop takes the re-reads only once no page is queued, in the order they were requested, and a failed attempt makes the request wait again, in its place, up to the retries of a first reading, then fail, the page still read. The new reading is kept as a first reading is, its files written into the store and published in the document's folder, and the same transaction makes it the page's current reading, appends the page's journal line, whose cause is `reread`, and deletes the request; the document is then re-assembled, and its last update stays as it was, so that the book keeps its place in the library's list. A change of the page's rotation drops the request and queues the page for its reading, and a request left being read when the api stopped waits again at its next start. A book's re-read is a row of the `document_rereads` table whose pages are such requests, which name it: its launch saves a restore point of every page of the book, a row of `restore_points` with one row of `restore_point_pages` per page, gives a request to each page whose current reading another engine made, or joins to it the request that such a page already has, and records the re-read, all in one transaction that touches no document; the OCR loop then reads its requests as it reads a page's own, in the book's reading order, and a page's own request made again leaves the book's re-read, a request that waits or is being read keeping its state and its place in the line. A paused re-read keeps its requests, and the OCR loop takes none of them until it is resumed, which wakes the loop. A canceled re-read reads no page again after the one being read, which lands if it lands: the OCR loop takes none of its requests, and those that wait are deleted, at the cancel, at the end of an attempt that would wait again, and at the start, after a request left being read waits again.
7. The page's owner may choose any of its readings as its current one, made at the page's current rotation, while the page is read and the store keeps that reading's files under their recorded sizes. Under the document's lock, the api publishes the chosen reading's files in the document's folder, as a new reading's are, then, in one transaction, reads the page again and records nothing if its generation, status, rotation or current reading changed meanwhile, since a change of rotation or a page queued again takes no document's lock; otherwise it makes the reading the page's current one, with its detected numbers and summary, keeps the page on it (the `kept_at` and `kept_reading_id` columns of `pages`, both set or both null, the reading held by its row), deletes the page's re-read request, so that a re-read under way finds its claim stale and drops its result, appends a journal line whose cause is `chosen_by_owner`, and touches the document. When the publication fails, or the page changed, the api publishes the page's current reading again before it refuses the choice. The document is then re-assembled from the store. A kept page stops being kept in the transaction that makes current a reading its owner asked for, whose journal cause is `reread` or `rotation`, and not before it lands: it stays kept while that reading waits, is under way or fails; the owner may also end the kept state at once, which changes no reading.

## Library layout (LIBRARY_DIR) — the deliverable for agents

```
ScanMyLib/
  INDEX.md                      # human/agent index of all documents (title, author, coverage, link)
  library.json                  # same, machine-readable
  .trash/                       # deleted documents/pages are moved here, never hard-deleted
    <slug>-<time>/              # a deleted document: its folder, as it was
      store/<document-id>/      # and the folder that the store kept for it
    <slug>-<time>-store/        # or here, when a symbolic link or a file stood at its name, or its folder held a store
      store/<document-id>/
    <slug>-<time>-page-<key>/   # a deleted page: its files, under their paths in its document's folder
      store/<document-id>/<page-id>/  # and the folder that the store kept for it
  .store/                       # the api's own: what it keeps of each page, under ids, read-only
    <document-id>/<page-id>/
      scan.<ext>                # the scan of the page, as received from the phone
      readings/<reading-id>/    # one OCR result of the page, laid out as a document's folder is for one page
        pages/<key>.md
        images/<key>_<n>.jpg
        ocr/<key>.json
  .database-copies/             # the api's own: copies of its database, which bring the library back
    scanmylib-<YYYYMMDD>T<HHMMSS>Z.db  # a copy, named by the moment it was taken, in UTC
    unfinished-copy.partial     # a copy being written, renamed once it is whole
    earlier-<YYYYMMDD>T<HHMMSS>Z/  # the copies of an earlier database, set aside when the api started on a new one
    earlier-<YYYYMMDD>T<HHMMSS>Z.pending/  # such a set-aside not yet synced, which the next start finishes
  <slug>/                       # one folder per document, slug from title at creation (stable)
    document.md                 # assembled Markdown: YAML front matter + pages in reading order
    document.json               # metadata + ordered page list + coverage/gaps (+ per-page info)
    pages/<key>.md              # one Markdown file per scanned page (images → ../images/...)
    images/<key>_<n>.jpg        # illustrations/photos cropped by the OCR layout model
    ocr/<key>.json              # raw OCR result: blocks with labels, bboxes, reading order
    scans/<key>.<ext>           # original photo as received from the phone
```

A page's Markdown, illustrations, raw OCR result and scan are hard links to the store's files: those of its current
reading, and its scan. A reading's folder mirrors a document's folder for one page, so that the Markdown's references
to its illustrations (`../images/<key>_<n>.jpg`) resolve inside the reading as they do in the document.

The documents' folders, `INDEX.md` and `library.json` are the output of the library, which agents read. The output
is derived from the database and the store, and is never a source: the api takes nothing from it to write it, apart
from the text of the one kind of page described below, which the store does not hold. It writes `document.md`,
`document.json`, `INDEX.md` and `library.json` again at each change, each aside and then renamed over the last one, so
that a reader never finds one half written, and it puts back the names of the per-page files that are missing. The
output is no storage space: the api neither keeps nor removes a file or a folder that someone else put in a
document's folder or at the library's root. It leaves it where it is, and nothing promises that it stays; such a
file moves, to the trash, only when it stands at a name that a publication takes, or with the document or the page
that a deletion moves there.

`document.md` takes the text of each page from the store: the Markdown that the store keeps for the page's current
reading, read without following a link, and never the file at `pages/<key>.md` of the document's folder. So that name
missing, or a file that someone put there, changes nothing of `document.md`. A page whose current reading has no
Markdown in the store, as in a library restored without its `.store/`, is never published as a blank page: its
marker says `reading missing`, no text follows it, and each assembly logs a warning that names the page, its document
and the reading. An empty Markdown in the store is a blank page, with its plain marker and no warning.

One kind of page still takes its text from its document's folder: a page that is read and has no recorded reading, as
a library written before the store holds until the reconciliation below adopts its OCR output, and for as long as it
cannot, as under a `pages/` that is a symbolic link. The store keeps nothing of such a page, so its text is the
Markdown that its document's folder holds for it, empty when that file is missing, and it has no reading to miss: no
marker says so and nothing is logged. That file is the one that an adoption takes in as the page's first reading, so
the text of a page does not change when the page enters the store. A page whose row holds a name that the store
builds no path from, which the store cannot hold, takes its text from its document's folder in the same way.

Each assembly of a document, which follows each of its changes, first puts back the names that its pages lost in its
folder, from what the database records: a name of a page's scan, or of a file of its current reading, that is missing
becomes a hard link to the store's file again, and so does a name left on another file of the page's store folder, as
a dropped result leaves it. It does nothing else, which leaves the rest to the reconciliation at the next start: it
compares no content, so a copy of the store's file stays as it is, as every file of someone else does; it removes no
name, so a name that the current reading lacks stays; and it makes no name under a folder that is a symbolic link. A
page whose scan the store lacks, or keeps under another size than the one recorded, gets no name of that scan, and a
page of whose current reading the store lacks a file, or keeps one under another size, gets no name of that reading:
each is logged as a warning, at each assembly, as is a page one of whose names the store builds no path from, which
gets none. A name that cannot be made, as on a disk that refuses the link, is logged as a warning with its page and
never stops the document: a scan's name that fails leaves the names of the page's reading to be put back, and the
other way round, the other pages go on, `document.md` and `document.json` are written all the same, and the next
change tries again. An assembly that put names back says how many in one line of the log. In a document one of
whose completions was canceled, no name is put back until the api stops, and the next start gives the names back.

The store lies inside the library so that a hard link, which never crosses a filesystem, can publish each of its files
in a document's folder: the same file under a second name, which takes no more disk. The api checks that the library
can make one before it opens its database, and refuses to start, the database as it was, when it cannot. A file of the
store is read-only, and so is its published name, since a hard link shares its mode: a write in place through that
name would change what the store keeps.

Deleting a page moves its scan and the files of its current reading from its document's folder to a trash folder,
then the folder that the store keeps for it, with its scan and every reading, into that trash folder, under
`store/<document id>/<page id>/`, and only then removes its rows. Deleting a document moves its folder to the trash,
then its folder of the store inside it, under `store/<document id>/`. Where what stands at the document's name is a
symbolic link or a file, not a folder, or a folder that already holds a name `store`, the store's folder moves instead
to a trash folder of its own beside it, `.trash/<slug>-<time>-store/`, under the same `store/<document id>/`, so that
it never leaves the trash through a link. The published names show which reading was current, and the ids in the path
say where the folder goes back; the two are names of the same files, so the trash holds each once. Of a page's
illustrations, only the names `<key>_<n>.jpg`, where `<n>` is a number, are the page's: a new reading or a deletion
leaves any other image where it is. A deletion that fails midway leaves the page or the document in the database, and
deleting it again moves what is left.

At each start, the api reconciles the store with the documents' folders, in the background: it answers requests
meanwhile, and the OCR loop starts once the reconciliation has ended, so that no page is read while its files are
looked at. Document by document, under the lock that an upload, a new reading and a deletion of that document take,
it first adopts the scans of a library written before the store: a page that has no record of its scan gets the file
that its document's folder holds at `scans/<key>.<ext>` linked into the store, as `scan.<ext>` in the page's folder,
made read-only, then hashed from the store's name and recorded, the rows of a document in one transaction once its
files are in the store. Nothing is copied, moved or renamed: the file gains a second name and loses its write
permission, so an api of before the store still reads the library as it left it. Only a regular file is adopted,
read without following a link: a symbolic link, wherever it leads, a directory or nothing at the scan's name is
logged and left as it is, and what a link leads to keeps its mode and gains no name. The folders that lead to the
scan are held to the same rule: a document whose folder, or whose `scans/`, is a symbolic link is logged with its id,
and nothing is adopted from that folder, whose names stay as they are. A stop before the rows leaves
files in the store that the next start finds there, by their inode, and records. Where the store already keeps a
scan for the page as another file, the adoption follows the rule of an upload: a store scan of the same content, by
size then SHA-256 computed from the two files, is kept and recorded, and the document's copy becomes a hard link to
it again; one of another content sends the page's whole store folder to the trash first, in a trash folder of the
form of a deleted page's, and the document's scan is then adopted. The OCR output of such a library is
adopted the same way, as the first reading of its page: a page that has no reading and whose folder holds its Markdown
at `pages/<key>.md` gets a reading folder in which its illustrations `<key>_<n>.jpg`, its raw OCR result and, last,
its Markdown are linked, each made read-only, hashed and recorded, and that reading becomes the page's current one,
with a line in the page's journal from no reading to that one, whose cause is `adoption`, written in the same
transaction at the moment of the adoption. The Markdown is what makes an output whole: a page without one, such as a page never read or the raw result and the
illustrations that a failed attempt left, gets no reading, and its files stay as they are. A raw OCR result is not
required: the identity of the engine is read from the one the reading holds, cleaned as that of any reading, and stays
unknown when the result is missing, larger than 16 MiB, malformed or silent about it. The page's row is not changed
beyond its current reading: the reading takes the row's detected numbers and summary, the moment of that summary, or
that of the adoption when the page has none, and the page's rotation only when the page is read, since the output of a
page that waits or failed may come from an earlier rotation. Its settings stay unknown, since nothing recorded what that
output was asked for, as do those of every reading recorded before the readings recorded their settings. Each of these files is held to the rules of a scan: a
regular file, read and linked without following a link, under folders of which none is a symbolic link, so a linked
`pages/`, `ocr/` or `images/` gives nothing. A folder of readings that no row names and whose every file is the file
that the document publishes at the same path is the page's output already, as a stop between the links and the rows
leaves it: the adoption completes and records that folder instead of making a second one, never takes an empty one,
and takes one that holds the Markdown before one that does not. It then publishes again the scan and the current
reading that the database records for each page: a name that is missing,
as after a file was removed by hand or a publication was interrupted, becomes a hard link to the store's file again;
a name left on another file of the page's store folder, such as another reading's, goes back to the recorded one; and
a name that the current reading lacks, such as an illustration that a failed attempt left, is removed when it is a
file of the page's store folder. It sends nothing to the trash: any other file found at one of the page's names, a
symbolic link into the store included, is a file of someone else, which it leaves where it is. The one exception is a
regular file whose content is exactly that of the store's file it stands for, under another inode, which is what a
backup or sync tool without hard links puts back: the name becomes a hard link to the store's file again, with the
same content, and the disk stops holding the file twice. The two files are compared by size,
then by SHA-256, both hashes computed from the files at that moment and never taken from the database: a store file
whose content changed since its hash was recorded then differs from the copy, which may be the last good one, and the
copy stays, counted with the files left alone. The copy is read without following a link, under folders of which
none is a symbolic link, and its inode, size, modification time and change time are read before and after its hash:
a copy that changed meanwhile stays as it is. That narrows the window and does not close it: what a tool still
writing puts at the name between that second look and the rename is replaced. The window is accepted, since closing it
would leave the page's name without a file for a moment, where the replacement never does. Contents
are compared at the start only: when a page is read, a copy of equal content goes to the trash like any other file.
Under a document's folder, or a `scans/`, `pages/`, `images/` or `ocr/`, that is a symbolic link, it makes no name
again and removes none: where the link leads is not a folder of the library, and may lie on another filesystem, where
no hard link to the store can be made.
A page whose record
names a file that the store lacks, or keeps under another size, is logged and left as it is: no row changes because a
file is missing, since a library mounted at the wrong place would otherwise empty the database. A page that has a
name from which the store builds no path, an id that is not a lowercase hyphenated UUID, a key or a scan's extension
outside its format, is logged with its document's id and left as it is, and the other pages of its document are
reconciled and adopted. A document that fails, on a disk error, a file the api may not
link or an id of its own that the store refuses, is logged with its id, the others go on, and the next start tries it
again. The api then counts and logs the folders of the store that no row names, such as the folder of a failed
attempt, and never moves one: a database that is empty or older by mistake would otherwise send the whole store to the
trash. One line of the api's log ends the reconciliation, with the documents reconciled, those that failed, the scans
and the readings adopted, the pages without a reading, the files of someone else left alone, the folders that no row names and the time taken. A failure
outside a document is logged as an error and the OCR loop starts all the same; only a shutdown that interrupts the
reconciliation leaves the loop unstarted.

An api of before the store, started on that library with the database it had then, as the rollback of a deployment
does, reads and writes the library as it always did: a hard link is a regular file to it, so it finds every page's
files and assembles every document, and it never looks into the store, where nothing changes. It reads a page again
by moving the page's files to the trash and writing new ones, and deletes a page or a document by moving its files to
the trash. When the api of the store then starts on that database, it adopts the library again from the documents'
folders, by the rules above: a page whose files the older api left alone still publishes the files of a reading
folder, and is recorded under that folder, with no second one; a page that the older api received or read again is
adopted as its document's folder shows it, in a new reading folder, even when its files hold the bytes of an earlier
reading; a reading that the older api replaced, and the store folder of a page or a document that it deleted, stay in
the store, where no row names them. So after a rollback the database says which documents, pages and current readings
there are, the store keeps every file, and a folder of the store that no row names stays there: each page has one
current reading, the one its document's folder shows, and the readings that no page shows any longer stay whole,
unnamed, in a place on the disk that emptying the trash does not free. An adopted reading takes the detected numbers,
the summary and the rotation of the restored row, which may describe an earlier reading than the one adopted: a page
read again between the backup of the database and the rollback keeps its newer text with them, until it is read again.
An api refuses a database of a newer schema version than its own ("unsupported database schema version"), so a
rollback to an older api always puts back a database of that api's version: the backup of the state that
`scripts/deploy.sh` took right before the restart, or the copy that the upgrade saved, such as `scanmylib.db.v3.bak`
for the upgrade to the re-read requests. Every change made to the database after that backup is lost with it, the
re-read requests, the re-reads of whole books with the restore points saved before them, and the lines of the pages'
journals included: a page that the upgrade brought back to its book, since the older api had queued it to be
read again, is queued or in error again, as the older api left it.

`<key>` = `<captured_at as YYYYMMDD-HHMMSS>_<first 8 hex chars of page_id>` — stable, sorts by capture time.

`document.md` format:

```markdown
---
title: "Example Book"
author: "Jane Doe"
kind: book
source: "ScanMyLib — OCR PaddleOCR-VL-1.8"
pages_scanned: 42
coverage: "1–12, 45–60"
missing: "13–44"
updated: 2026-10-12T20:00:00+02:00
---

# Example Book

<!-- page 1 · scan 20261012-201530_1a2b3c4d -->

…page markdown (images as images/<key>_<n>.jpg)…

<!-- missing pages: 13–44 -->

<!-- page 45 · scan … -->
…

<!-- page 46 · scan … · reading missing -->

## Unnumbered pages

<!-- scan … -->
…
```

## The copy of the database

The library holds a copy of the api's database, so that the library folder alone holds everything that restoring a
copy (planned) will bring back: one folder to back up, or to move. The copies stand in `.database-copies/`, beside the
store rather than in it, each named by the moment it was taken, in UTC, to the second, in the basic form of ISO 8601:
`scanmylib-20261210T031500Z.db`. At that fixed width the names sort as the moments do, UTC repeats no hour when
daylight saving time ends, and the name holds no colon, which some filesystems and sync tools refuse. Only a regular
file under a name of that exact form is a copy, never a symbolic link: the api lists nothing else there.

- **When:** the api checks every four minutes, each check timed from the start of the one before, and copies when the
  database was written since its last copy, and at its first check after it starts, since a crash may have left
  changes that the run before did not copy. A change of a book therefore reaches a copy within four minutes and the
  time one copy takes, under five minutes while a check, its copy and its retention included, takes under a minute. A check that takes
  longer is logged as a warning, which says how long it took, so that copies falling behind the five minutes show;
  the next check then starts at once when the check outlasted the interval, and otherwise four minutes after the
  start of the one before, as timed on the api's event loop, whose own time a clock set back or forward never
  moves. When nothing changed, no copy is taken, and a sync tool has
  nothing new to upload. The count of writes is SQLite's own, so every write counts, whatever made it: a sign-in or a
  sign-out takes one more copy too. The revision is read before the copy starts, so a write that lands during a copy
  is copied again at the next check, never missed.
- **Consistent:** SQLite's `VACUUM INTO` reads one snapshot of the database from a connection of its own, while the api
  writes, into a scratch file beside the database in the state directory, `scanmylib.db.copy-scratch`. A copy is
  never the database that the api keeps open, nor a raw copy of its file, which WAL leaves inconsistent.
- **Without web sessions:** the sessions are deleted from the scratch file, which a `VACUUM` then rebuilds, so that no
  freed page keeps a session's bytes. The copy is one standalone file, in rollback-journal mode, and it keeps the
  schema's version. Neither a session nor a file of SQLite ever stands in the library: the scratch file and SQLite's
  own files stay in the state directory, and a leftover of a crash there is cleared before the next copy.
- **Whole at its name:** the finished copy is written at `unfinished-copy.partial`, in the same folder, synced, renamed
  to its name, and the folder is synced: no unfinished file ever stands at a copy's name, so a backup or a sync tool
  may read the folder at any moment. The first copy makes the folder, and each copy kept then syncs the library's
  root, whether or not it made the folder, so that a power loss never takes the folder with a copy reported kept, even
  a folder that a stopped api made and never synced. A copy taken within the same second as an earlier one replaces it,
  and the aside file that a stopped api left is cleared before the next copy.
- **Retention:** after each copy it keeps, the api keeps the copy just written and the newest copy of each of the seven
  days before its day, and removes its other copies, so that the folder holds at most eight. The days are those of the
  server's time zone, the owner's, at the offset of the copy just written. A copy dated after the copy just written,
  as a clock set back leaves, is removed too, since the copy just written holds all it held: a new database sets the
  earlier copies aside first. The retention removes only names of the copies' exact form, at the folder's top level,
  never a file of someone else, the aside file or a set-aside folder, and a copy that failed removes nothing. A
  removal that fails is logged as a warning of its own, which names the copy, and the other removals go on, so that
  one copy that cannot be removed never keeps the others; the copy it follows stays kept, so that no check copies
  again an unchanged database, and the retention runs again after the next copy.
- **Failures:** a copy that fails is logged as a warning, its aside file removed, and tried again at the next check;
  the api goes on answering. A symbolic link or a file at the folder's name fails every copy, so that none is written
  through a link.
- **Start and stop:** the copies start with the api, beside the store's reconciliation, which they do not wait for: a
  copy is a consistent snapshot whatever runs, and the reconciliation's writes are copied at a later check. Docker
  gives the api a minute to stop, the `stop_grace_period` of its service in `compose.yaml`, rather than its default
  of ten seconds, which a copy in progress and the last one could outlast. Each step of the stop runs even when one
  before it failed, whose error still stops the api, and the log of the stop names the last copy, or says that the
  database is unchanged since the copy before, so that the owner sees that copy complete. At the stop, once nothing
  else writes, the api lets a copy in progress finish, then takes a last copy if the database
  changed since the one before, so that a library moved right after the stop holds everything.
- **A new database:** when the api starts without a database, as after the loss of the state directory, and the
  folder holds copies, it moves them into `earlier-<moment>/`, named by the moment of the start in the copies' own
  form, such as `earlier-20261210T031500Z/`, before it creates the new database, and logs a warning that names that
  folder. It moves the copies alone, regular files of the copies' exact name, and leaves a folder or a symbolic link
  at such a name where it stands. Otherwise the new database's copies would take their place as the latest, though they may be all that
  remains of the database that was lost. The copies are first moved into `earlier-<moment>.pending/`, a name that no
  copy and no finished set-aside takes; that folder and the folder of the copies are synced, then it is renamed
  `earlier-<moment>/` and the folder of the copies synced again, all before the new database is created, so that a
  power loss never leaves a new database beside copies back at the top level. A set-aside that fails, as when anything
  already stands at the name `earlier-<moment>`, stops the start before the database is created, so that the next
  start, still without a database, tries again: it first finishes, in the same steps, each `earlier-<moment>.pending/`
  that a failed sync left, and syncs the folder of the copies even when no copy is left to move, so that a rename whose
  sync failed lasts too. It never opens a finished `earlier-<moment>/`, so that one that cannot be read never stops a
  start. The api never removes a set-aside folder, pending or finished. A start on the database it
  created sets nothing aside, and a missing folder, or a symbolic link or a file at its name, holds no copy to set
  aside.

The policy, when a copy is due and how the folder keeps it, names no engine: SQLite's adapter makes the copy behind a
port of the application, and another engine would bring its own. Restoring a copy is planned.

## Page numbering & ordering (out-of-order, multi-session scanning)

For each page:

- `detected_numbers`: strings from OCR blocks labeled `number` (page-number blocks). If none, fall back to a standalone number at the very start or end of a `header`/`footer` block text (`^\s*(\d{1,4})\b` / `\b(\d{1,4})\s*$`). Arabic `^\d{1,4}$` → int. Roman numerals (`^[ivxlcdm]+$`, case-insensitive) → front matter (sorted before arabic pages). Two consecutive arabic numbers (n, n+1) on one image → spread: number = n, `number_end` = n+1.
- Effective number = `manual_number` (set by the user) ?? detected ?? `hint_number` (from the phone) ?? inferred.
- Inference: within the same `session_id` ordered by `seq`, a page without number takes `prev + d` from the nearest previous numbered page (distance `d` in seq), in its numbering system (arabic, or roman front matter), unless that reaches the next page numbered in that system (an unnumbered plate between pages 12 and 13 stays unnumbered); without a previous numbered page, `next − d` from the nearest following one (only if ≥ 1). No system is carried across the start of the main text (page 1): between a roman page and an arabic page n, the page `d` before n is `n − d` when that is ≥ 1 (and above the previous arabic page of the session, if any), else front matter `prev + d` — xxv, ?, ?, 3 gives xxv, 1, 2, 3 and xxv, ?, ?, 2 gives xxv, xxvi, 1, 2. Between an arabic page and a roman one (front matter scanned after the main text), only the arabic `prev + d` applies, below the next arabic page: no roman number is counted back. Manual numbers always win, and anchor the inference like the other numbers. `number_source = "inferred"`.
- Duplicates: among non-excluded `done` pages with the same effective number, the most recently captured one wins; others get `duplicate_of` and are left out of `document.md` (kept on disk, visible in UI).
- Placement: the pages of the reading order (`done`, not excluded, not duplicates) sit on a number line, at `position ?? natural ?? anchored` (API field `placement`: `manual`, `number`, `session`, or `unplaced` when none applies):
  - `natural`: page n (or the spread n–n+1) at n, roman front matter v at v − 10000 (before page 1); none without effective number.
  - `position` (column `pages.position`, REAL): a place chosen by the user, set only by `PUT /api/documents/{id}/order` and cleared by its `DELETE`. It changes neither the number nor the label, coverage or duplicates.
  - `anchored` (no position, no number): within the page's session, `prev + d × 0.0001` from the nearest previous page that has a position or a number (distance `d` in seq), else `next − d × 0.0001` from the nearest following one. Excluded pages are not anchors; duplicates and pages waiting for OCR are. The title page and preface scanned just before page 1 stay before it; a plate stays after the page scanned before it.
- Reading order: placed pages by (place, captured_at, id); then unplaced pages (e.g. unnumbered pages scanned in a session of their own) by (session start, seq, captured_at), under "Unnumbered pages" when other pages have a number. If no page has a place (typical for letters/forms), that is the capture order. A gap in the numbering is marked just before the page that follows it.
- Manual order (`PUT /api/documents/{id}/order`, the ids of exactly the pages of the reading order, else 409): only the pages the user actually moved get a `position` (plus, when needed, a session neighbor that would otherwise follow a moved page). Numbered pages keep their natural place along a longest increasing subsequence; unnumbered pages whose automatic place (session anchoring, or unplaced at the end) already gives the wanted order keep no position. Every trial is checked against the real layout, so the result is always exactly the wanted order, and a page scanned later still slots in by its number. Details and examples: `docs/API.md`, "Page order". `DELETE …/order` returns to the automatic order.
- Coverage: ranges of effective arabic numbers of included pages, plus gaps between min and max.

## OCR engine

PaddleOCR-VL-1.8 pipeline (`pipeline_version="v1.8"`: PP-DocLayoutV4 layout detection + reading order, VL recognition by the 0.9B model served by vLLM inside the sandbox; optional orientation classification and UVDoc unwarping). The sandbox protocol (`docs/OCR_SANDBOX.md`) is engine-agnostic: another model can be plugged in by implementing a new worker.
