# ScanMyLib

ScanMyLib turns an Android phone and a Linux PC with an NVIDIA GPU into a book and document scanner whose output AI
agents can read. Pages are photographed on the phone, a few at a time, in any order and over as many sessions as
needed. The PC runs them through **PaddleOCR-VL-1.8**, locked in a Docker sandbox without network access, and files
each document on disk as Markdown, with its illustrations, in reading order. The phone app and the web UI are in
English, and in French on a phone or browser set to French.

```
Phone (ScanMyLib app)  ──Wi-Fi──▶  PC: api ──socket──▶ OCR sandbox (GPU, no network)
                                        │
                                        ▼
                             LIBRARY_DIR/<document>/document.md + images/
```

## Features

- **Partial, out-of-order scanning.** Pages arrive in any order, in several batches; they are put back in order from
  their printed page numbers, and the coverage ("1–12, 45–60") shows which pages are not scanned yet.
- **Structured output.** One Markdown file per document and per page, tables in HTML, formulas in LaTeX, illustrations
  cropped into image files, plus a machine-readable index of the library.
- **Untrusted OCR stack kept apart.** PaddlePaddle, vLLM and the model run in a container with no network, no access to
  the host's files and no privileges. Their output is treated as untrusted data.
- **Nothing installed on the host.** Every service, build and test runs in Docker containers.
- **Offline-tolerant phone app.** Pages wait on the phone until the PC is reachable.

## Requirements

- **PC**: Linux on x86-64 with Docker Engine and Docker Compose v2, and the NVIDIA Container Toolkit configured for CDI
  (`nvidia.com/gpu=all`). Also `git`, `bash`, `curl` and `python3` (standard library only).
- **GPU**: an NVIDIA GPU of the Turing generation (RTX 20 series) or newer, with an NVIDIA driver 580 or newer (the
  sandbox uses CUDA 13 builds of vLLM), and about 5 GB of free VRAM while pages are processed. The model is unloaded
  when idle. See "OCR engine" for cards with less than 24 GB.
- **Disk**: about 17 GB for the OCR sandbox (environments and models), 3 GB for the Android toolchain, plus the library;
  a deployment that installs a new sandbox (`--new-sandbox`) needs 36 GiB free next to it, and keeps the replaced one,
  17 GB, until you remove it.
- **Library**: `LIBRARY_DIR` on one filesystem that makes hard links, as ext4, XFS, Btrfs, ZFS and NTFS do. FAT and
  exFAT, as on many USB disks, do not, nor do some network shares and cloud-drive folders: the api says so and refuses
  to start there.
- **Phone**: Android 8.0 or newer. The Google document scanner and the QR code reader of the app need Google Play
  services; without them, the app's own camera, photo import and manual pairing still work.
- **Development**: the GitHub CLI (`gh`), logged in, with which the pull requests are opened and updated, and their
  published screenshots cleaned up.

## Installation

The app is not published on a store: it is built and signed on the PC, with a signing key created there, and offered
for download by the web UI.

```bash
git clone https://github.com/madmatah/scanml.git ~/Dev/scanmylib
cd ~/Dev/scanmylib
git checkout "$(git describe --tags --abbrev=0)"   # the latest release
scripts/setup.sh          # images, OCR sandbox (~17 GB download), app, start, isolation and engine checks
```

The scripts treat `~/Dev/scanmylib` as the checkout production runs from (`DEFAULT_CHECKOUT` in
`scripts/lib/stack.py`). It runs releases only, published on GitHub with their notes (`CHANGELOG.md`).
`scripts/setup.sh` only performs a first installation; later releases are installed with `scripts/deploy.sh` (see
"Updating"). A failed isolation or engine check stops `ocr`; if the engine's libraries do not import in the new
sandbox, `scripts/setup.sh` also prints the commands that show why.

`scripts/setup.sh` writes `.env` from `.env.example`. The scripts accept only a strict format: one `KEY=VALUE` per line,
without spaces, quotes or comments after a value.

| Variable | Role | Example |
|---|---|---|
| `COMPOSE_PROJECT_NAME`, `IMAGE_PREFIX` | names of the containers and images | `scanmylib` |
| `LIBRARY_DIR` | the organized library | `/home/USER/Documents/ScanMyLib` |
| `DATA_DIR` | state, socket, caches, published app, backups, logs | `/data/USER/scanmylib` |
| `SANDBOX_DIR` | OCR sandbox (environments and models), read-only for the services | `/data/USER/scanmylib/sandbox` |
| `SANDBOX_SETUP_DIR` | where `ocr-setup` installs the sandbox (`SANDBOX_DIR`, production only) | `/data/USER/scanmylib/sandbox` |
| `ANDROID_DIR` | Android SDK, Gradle caches, the app's signing key | `/data/USER/scanmylib/android` |
| `PUBLIC_URL` | address of the PC as seen by the phone | `http://192.168.1.XX:8765` |
| `SCANMYLIB_TZ` | time zone of the dates written in the library (the PC's own, set by `scripts/setup.sh`) | `UTC` |

The services restart automatically with Docker (`restart: unless-stopped`); there is no system service to install.

## Pairing the phone

1. On the PC, open the web UI at the address printed by `scripts/setup.sh` (`http://localhost:8765/#token=…`), then
   the **Pairing** tab.
2. Scan the QR code of **Install the Android app** with the phone's camera to download the app, then install it. Android
   asks once to allow installs from the browser.
3. Open the ScanMyLib app. On the **Pair with PC** screen, tap **Scan the QR code** and aim at the QR code of **Pair the
   app with this PC**: the app then knows the PC's address and its access token. Without a QR code reader, type the **PC
   address** and the **Access token** shown under the QR code into the app's **PC address** and **Access token** fields,
   then tap **Test and pair**.

**Updates.** Once paired, the app asks the PC which app it publishes, when the library shows or is refreshed, at most
once an hour, and again once the library reaches the PC if it could not before. When it is newer, the library shows
"ScanMyLib X.Y.Z is available · Install": the app downloads it, checks it (the file the PC announced, the same app,
newer, signed with the same key), then hands it to Android, which asks to confirm. The first time, Android asks to allow
ScanMyLib to install apps, on a page of its settings; the install goes on when you come back.
**Settings › Check for updates** asks the PC at once.

**Appearance.** The app follows the phone's light or dark mode; **Settings › Theme** keeps it **Light** or **Dark**
instead. On Android 12 and later, **Settings › Wallpaper colors** replaces ScanMyLib's colors with the wallpaper's. On
Android 14 and later, the app follows the contrast chosen in the phone's accessibility settings.

The phone and the PC must be on the same network. Away from it, the app keeps the pages and sends them once the PC is
reachable again; the library says when the PC does not answer, with **Retry**, and when it no longer recognizes the
phone, with **Settings**, where **Change PC** pairs it again. To send pages from elsewhere, use a VPN (WireGuard,
Tailscale…) rather than exposing the port to the Internet.

## Scanning

- **New document**: title, author, kind (book or other), and **Flatten curved pages** (pages curved near the binding,
  done by the PC), on by default for a book and available for both kinds. **Create and scan** then opens the default
  camera, **Create and import** the photo picker. It works with the PC off: the PC gets the document with its first
  upload.
- **Scan** opens the default camera at once, with no question; in the library, the scan button of a card opens the
  document straight into it:
  - **Google scanner** (the default): detects the edges and crops the page. The **Google scanner retouching** setting
    chooses between **None — crop only** (the default), **Filters** and **Full** (filters plus finger and stain
    removal). This scanner never returns the original photo. To chain pages, tap "+" on its preview screen.
  - **Camera**: the app's own camera stays open. One tap is one photo and one page, at full resolution and without
    retouching. Turn the page and tap again, then **Done**. Only this camera asks for the camera permission.

  The arrow next to **Scan** (or a long press on it) opens the other camera for this time only, or from now on with
  **Use as default**; the default is also in the settings ("“Scan” opens"). If Google's scanner cannot start on the
  phone (no Google Play services), **Scan** opens the app's camera instead, until the scanner, chosen again in **Scan
  with…** or in the settings, starts.
- **Import** opens the photo picker: photos taken with any app, put back in shooting order (EXIF date) and sent as they
  are. JPEG, PNG and WebP are accepted (no HEIC). A photo that cannot be read (a cloud photo while offline…) or that is
  too large (over 40 MB or 120 megapixels) is skipped with a message; the others are imported.
- **Share** from the gallery or another app: select photos, then **Share › ScanMyLib**, and choose their document (or
  create one). They join its pages to send, as with **Import**, and the review of the pages to send opens; Back then
  returns to the document, then to the gallery.
- **Before sending**, the pages wait on the phone, on a screen of their own, "N pages to send", which opens as soon as
  a camera or the photo picker returns pages: tap a page to see it full screen, use the last tile to add more
  (**Scan**, **Import**, or **Scan with…** for the other camera), and **Send N pages** to queue them for upload. Full
  screen, swipe to the next or the previous page, pinch to zoom up to 2.5×, or double-tap to zoom to 2× and back
  (TalkBack: **Zoom in** and **Zoom out**), and **Remove** the page shown. The ⋮ menu under each page offers **Enlarge**,
  **Number…** and **Remove** (TalkBack: the actions of the page's tile).
  **Undo** puts a removed page back in its place for 10 seconds, until another page is removed, a camera or the photo
  picker opens, or the review ends.
  While pages are being prepared, their progress shows there, and an import can be canceled; leaving meanwhile loses
  none of them. Pages scanned during an import join the run as soon as they are copied, without waiting for its photos.
  **Close** (or Back) keeps the pages on the phone and returns to the document, whose banner then says "N pages to
  send" with **Review**; the library shows them too. **Delete these pages**, in the screen's ⋮ menu (**More options**),
  asks for confirmation, since these pages exist nowhere else.
- **Page numbers** (optional, in the review): each page shows its number under it, "Auto" until one is given, for the
  PC to read the printed number. Tap it (TalkBack: **Change the number**) to give that page a number, for a page whose
  number is not printed. With **Number the following pages in sequence** (on by default), the next pages follow on from
  it, down to the next page given a number, as the sheet's live line says ("Pages 2 to 4: 33 to 35"); a page that
  follows on shows a link before its number. While the field is empty, the sheet suggests a number (**Suggestion: 32**,
  tap it to fill the field): the page before's number plus one, or else the first page missing between the PC's
  ranges, or else the page after the PC's highest. **Clear** gives the page "Auto" again. Leave front matter (cover,
  title page, preface) on "Auto". The numbers stay with the pages while they wait on the phone, even when the app is
  closed.

The web UI can also add pages to a document, from the PC or from the phone's browser: import photos, or take a photo.

## Page order

Pages can arrive in any order, in several batches.

- **Number of each page**, by priority: the one typed by hand, else the printed one (read by the OCR), else the number
  given on the phone, else a number inferred from the neighboring pages of the same session. Roman numerals come before
  page 1.
- **Pages without a number** are placed next to their neighbors from the same session. Front matter scanned just before
  page 1 therefore comes before page 1, and a plate scanned between pages 12 and 13 stays between them. An unnumbered
  page scanned on its own, in a session without any numbered page, goes to the end ("Unnumbered pages"), where it can
  be placed by hand.
- **Manual order**: in the web UI, on a document, the **Organize** button. Drag and drop a page or a selection
  (Shift+click for a range), or use **Move selection…**. The displayed numbers do not change, only the order does.
  **Restore automatic order** undoes everything.
- **Coverage**: "1–12, 45–60" and the pages not scanned yet are shown in the app and the web UI.
- **Rescanned page**: the most recent one replaces the old one, which stays visible as a duplicate.

## OCR engine

OCR runs in the background. The model loads onto the GPU with the first page, then unloads after 5 minutes of
inactivity to free the VRAM for other workloads. Measured on an RTX 3090 (24 GB):

| | |
|---|---|
| model start | ~40 s (~70 s the very first time, measured with PaddleOCR-VL-1.6) |
| speed | ~1.5 s per page, ~37 pages per minute |
| VRAM while processing | ~4.4 GB (none when idle) |
| character error rate (19th-century French printed pages) | ~1.5 % on scans, 1 to 2 % on photos |

Settings in `.env`, applied with `scripts/prod.sh compose up -d ocr` in the production checkout:

- `OCR_IDLE_UNLOAD_S`: delay before the VRAM is freed (300 s by default).
- `OCR_VLLM_GPU_MEM`: share of the GPU's memory that vLLM reserves, 0.15 by default. That default is sized for a 24 GB
  card (about 3.6 GB); below that amount, vLLM does not start. On a smaller card, raise it to keep about 3.6 GB, for
  example 0.30 on 12 GB or 0.45 on 8 GB. Only the 24 GB setting has been measured.

Flattening of curved pages (UVDoc) is on by default for books. With PaddleOCR-VL-1.8, it lowers the errors on curved and
flat pages alike, for about 0.1 s more per page. Other documents keep it off by default, which is a separate choice. It
can be turned on or off in the document's details.

## Web UI

The web UI is served by the PC on port 8765 (`http://localhost:8765`), and can be opened from the phone's browser too.
Its header shows the state of the OCR engine. It is built from its TypeScript and React sources with the api's image,
and served as hashed files that the browser keeps until the next deployment changes them.

- **Library**: every document with its cover, its pages and its coverage.
- **Document**: the grid of pages (in the document, unnumbered, waiting to be read or failed, excluded, duplicates), the
  coverage, the readings (how many pages each OCR engine read, and which one is the current engine and which are older,
  unknown while the engine cannot be reached), a mark on each page that an older engine read, is being re-read, waits
  for its re-read or whose re-read failed, a filter that shows the pages an older engine read alone, with their count,
  a filter "Kept by you" that shows the pages whose reading you chose, with their count, the downloads of `document.md`
  and of a `.zip` archive, and:
  - **Re-read**, under the readings, unavailable while the OCR engine cannot be reached: reads the pages that an older
    engine read again with the current one, once you have seen which engines the pages leave, how many pages, the time
    and the disk space it takes, and the pages kept by you that it leaves out unless you tick "Re-read them too". A
    restore point of the book is saved before it starts, and the book keeps its text until each page is re-read.
    While it runs, the readings show its progress, the time left and the pages whose re-read failed, with **Pause**,
    then **Resume**, and **Cancel**: a paused re-read stays paused, even after a restart, and a cancel keeps the pages
    already re-read. A page that waits for the book's re-read, running or paused, can still be read again from its
    own screen, which takes it out of the book's re-read.
  - **Read document**: the whole document in reading order, as in `document.md`, with its formulas typeset. A marker at
    the start of each page opens that page, and a list of the pages jumps to any of them.
  - **Organize**: reorder the pages by hand (see "Page order").
- **Page**: the scan next to the recognized text, the page number (a number typed by hand corrects it), rotation,
  exclusion from the document, reading the text again, deletion, the notice of a page kept by you, whose reading you
  chose, with "Let re-reads update it again", and:
  - **Compare readings**: the timeline of the page's readings, and its scan beside its current reading and the one
    picked in the timeline, each with what read it and with which settings, what changed between the two texts marked,
    a long change shortened, and how much longer or shorter the picked reading is; "Make this reading current" brings
    the page back to the picked reading, which keeps the page from re-reads, unless the reading was made at another
    rotation of the page, whose reason the pane shows in its place.
- **Pairing**: installing the app and pairing a phone.

## Output

```
ScanMyLib/
  INDEX.md                  # list of documents: title, author, pages, coverage, link
  library.json              # same, machine-readable
  example-book/
    document.md             # the whole document in reading order (YAML front matter)
    document.json           # metadata, page order, coverage, missing pages
    pages/<scan>.md         # one page = one Markdown file
    images/<scan>_<n>.jpg   # illustrations and photos cropped from the pages
    ocr/<scan>.json         # raw result: blocks, positions, labels
    scans/<scan>.jpg        # original photos
```

`document.md` holds markers such as `<!-- page 42 · scan … -->`, so that an agent can cite a page. Tables are HTML and
formulas are LaTeX, as the model produces them.

Nothing is ever erased: deleted documents and pages go to `LIBRARY_DIR/.trash/`.

These folders are what ScanMyLib publishes, not a place to keep files of your own: it writes them again from
`.store/`, below, at each change of a document. A file or a folder that you put in a document's folder, or beside
the documents, is left where it is, except at a name that ScanMyLib publishes: ScanMyLib neither keeps it nor
removes it, so nothing promises that it stays, and it goes to the trash with its document when you delete that
document. Keep your notes elsewhere.

The library also holds `.store/`, a hidden folder that belongs to the api: do not edit, move or remove what it holds.
It keeps the scan of each page and every result of its OCR, and the page's files in `scans/`, `pages/`, `images/` and
`ocr/` are those same files under a second name (hard links), so each takes its place on the disk once. Both names
are read-only, and so is any other name you linked one at: such a file is never edited in place. `document.md`
takes the text of each page from `.store/`, not from the page's file in `pages/`: a file that you put in place of
that one changes nothing of `document.md`, and the api moves it to the trash the next time it reads the page. A
page's file that you delete from `scans/`, `pages/`, `images/` or `ocr/` comes back at the next change of its
document, as the same hard link. Only a
page of a library written before `.store/` existed still gives `document.md` the text of its file in `pages/`, until
the check below takes that file into `.store/`, and for as long as it cannot. A deleted page or document goes to the trash with what `.store/` kept of it, every result of its OCR
included, in a `store/` folder inside its trash folder, or in a trash folder of its own, named after the document's
and ending in `-store`, when a symbolic link or a file, not a folder, stood at the document's name, or when its
folder already held a `store`.

Each time the api starts, it checks every document's folder against `.store/`, in the background, while it already
answers; pages wait for the end of that check to be read. On a library written before `.store/` existed, that check
first takes each scan and each page's text, illustrations and raw OCR result into `.store/`: the file stays where it
is in `scans/`, `pages/`, `images/` or `ocr/`, gains its second name there and becomes read-only, and nothing is
copied. A file that is a symbolic link, or
anything but a regular file, is left as it is, with a line in the log, and so is every file of a book whose folder,
or whose `scans/`, `pages/`, `images/` or `ocr/`, is a symbolic link. A page whose text is missing keeps its other
files as they are. A page's file that is missing from its document's folder
comes back, as the same hard link. A file that you put at one of a page's names stays where it is, and nothing goes to
the trash; only a file whose content is exactly that of the file `.store/` keeps for that name, as a restore without
hard links leaves it, becomes the hard link again, and so read-only. One line of the api's log ends the check, with what it found: in the production checkout,
`scripts/prod.sh compose logs api` shows it, as the line that starts with `store reconciled in`. A folder of
`.store/` that the database does not name is counted in that line and left where it is.

The library also holds `.database-copies/`, a hidden folder that belongs to the api, like `.store/`: it keeps copies of
the database, so that the library folder alone holds everything that restoring a copy (planned) will bring back. Each
copy is named by the moment it was taken, in UTC (`scanmylib-20261210T031500Z.db`), and the api writes a new one
within five minutes of a change and removes its own older ones, as [Backup](#backup) says, as long as each copy
succeeds and each check for a change, the copy and the removal of the older ones included, takes under a minute. A
file named `unfinished-copy.partial` there is a copy still being written: never take it for one. A folder named
`earlier-<moment>` there holds the copies of an earlier database, which the api set aside when it started without
one, and a folder named `earlier-<moment>.pending` such copies that the api is still setting aside, which its next
start finishes.

## Backup

- `LIBRARY_DIR`: the library itself, `.store/` included, with a tool that keeps hard links (`rsync -H`, for example):
  one that does not copies each scan and each file of a page twice, once under each of its names. Restore it onto a filesystem that makes hard
  links ([Requirements](#requirements)). After a restore that did not keep the hard links, the first start of the api
  reads every file of the library once, and links again each file of a document's folder whose content is exactly
  that of the file `.store/` keeps for it; a file that differs stays as it is. `.store/` is where the text of each
  book comes from: in a library restored without it, or without some of its files, `document.md` shows each page
  whose text `.store/` lacks as `reading missing`, without a text, and the api's log names that page, until
  `.store/` is restored or the page is read again. The page's file in `pages/` stays as it is meanwhile.
  The library also holds copies of the database, in `.database-copies/`: the latest one holds every change made more
  than five minutes before, as long as each copy succeeds and each check for a change, the copy and the removal of the
  older ones included, takes under a minute. The api's log tells otherwise: a warning that starts with
  `cannot copy the database into the library` says that a copy failed, which leaves the one before it the latest
  until a later check copies again, and another that a check took longer. The copy the api takes when it stops holds
  every change. Before you move the library,
  stop the api, `scripts/prod.sh compose stop api` in the production checkout, which gives it a minute to finish its
  last copy, then check that it completed: after its line `Waiting for application shutdown.`,
  `scripts/prod.sh compose logs api` shows either a line that starts with
  `the database was copied into the library at the stop:` and names that copy, or the line
  `the database is unchanged at the stop since its last copy into the library, the latest there`, then the line
  `Application shutdown complete.`. With both lines, the newest copy holds every change; without them, it may not, and
  the lines before say what failed. Each copy is a whole database,
  without the web sessions, written aside then renamed, so that a backup or a sync tool may copy the folder at any
  moment. Restoring the database from a copy (planned) will ask the web UI to sign in again, since a copy holds no
  web session. The api keeps the latest copy and the newest copy of each of the seven days before it, and removes its
  other copies, so a backup of the library holds a week of daily copies. When the api starts without a database, as
  after the loss of `DATA_DIR/state`, it first moves the copies
  it finds into a folder of their own, `.database-copies/earlier-<moment>/`, and its log names that folder: the copies
  of the new database never take their place, and the api never removes them. If they cannot be moved, the api does
  not start, and its log says why; it tries again at its next start, which first finishes a set-aside that the failure
  left unfinished, in `.database-copies/earlier-<moment>.pending/`, so that the copies moved before it stay moved
  through a power loss.
- `DATA_DIR/state`: the database (page order, manual settings) and the access token, which no copy in the library
  holds. Each deployment also copies it into `DATA_DIR/backups/`.
- `ANDROID_DIR/keystore`: the app's signing key. Without it, a new version of the app cannot update the installed one.

Everything else can be downloaded again: the OCR sandbox by `ocr-setup` (`scripts/setup.sh` on a new installation,
`scripts/deploy.sh --new-sandbox` on an existing one, into a `SANDBOX_DIR` created empty if it was lost), the Android
toolchain by the next app build.

## Security

The OCR sandbox has **no network access**, sees **none of the host's files** besides its models, its socket and its
cache, and runs read-only and without privileges. Details and checks: [`docs/SECURITY.md`](docs/SECURITY.md) and
`scripts/verify-sandbox.sh`, which tests the isolation of the running service.

## Operations

In the production checkout:

```bash
scripts/prod.sh compose ps                 # state of the services
scripts/prod.sh compose logs -f api ocr    # logs
scripts/prod.sh compose restart api        # restart the api
scripts/prod.sh compose down               # stop everything
scripts/verify-sandbox.sh                  # prove the sandbox is isolated
```

`scripts/prod.sh compose` runs docker compose with production's `.env` and nothing else: plain `docker compose` would
also read the shell's environment (`COMPOSE_*`, `DATA_DIR`…), which overrides `.env`. It only runs in the production
checkout, and refuses builds and one-off containers, since production changes only through `scripts/deploy.sh`. `up`
applies what the checkout describes, so it needs a clean release, and never builds; `restart` works in any state.

## Updating

A new version is a release, published on GitHub: its tag `vX.Y.Z` and its notes, also in `CHANGELOG.md`. It is
installed from the production checkout:

```bash
git fetch --tags origin
git checkout v0.3.0            # the release to install
scripts/deploy.sh --dry-run    # checks and plan; changes nothing
scripts/deploy.sh --apk        # deploys, and publishes the new app
```

`scripts/deploy.sh` refuses to run outside the production checkout, with local or untracked changes, on anything but
a release published on GitHub (the commit of its tag on `origin`), on a release older than the one production runs
(unless `--allow-downgrade`), or when `.env` is not production's. It then:

1. builds the images from the commit (`git archive HEAD`), on the current image of each base tag, which it pulls from
   Docker Hub, and the web UI with them, whose packages come from npm's registry unless Docker's build cache holds
   them; if the build fails, Docker Hub or npm's registry out of reach included, production is unchanged;
2. checks that the new sandbox image imports the engine's libraries from the sandbox it will run, in a container of
   its own, isolated as the sandbox is; if it cannot, production is unchanged, and the deployment prints the
   `docker run` that shows why;
3. copies the state into `DATA_DIR/backups/state-<date>-v<version>/` (a consistent copy of the database, without the
   thumbnails, which the api rebuilds, nor the scratch file in which it builds the library's copy of the database; the
   last 10 are kept);
4. restarts `api` and `ocr`, checks their health, the sandbox's isolation, and that the engine's libraries import in
   the new sandbox (the sandbox is stopped if the isolation check or the engine check fails), and tags the images that
   now run `:deployed`, the rollback target;
5. with `--apk`, builds and publishes the new app, which the phones then offer to install (without it, phones keep
   their app).

It runs no tests: a release is tested before it is published, and the deployment checks the installation, not the code.

If a step fails, it says what state production is in and prints the commands to roll back to the `:deployed` images and
the backup of the state. A closed terminal does not interrupt it, and each run is logged in
`DATA_DIR/logs/deploy-<date>.log`.

Before updating from a release from before `.store/`, check:

- **the library's filesystem:** `LIBRARY_DIR` makes hard links ([Requirements](#requirements)), and no document's
  folder sits on another filesystem, as a mount point or a link to another disk would put it: a hard link never
  crosses from one filesystem to another;
- **each backup or sync tool that reads the library:** whether it keeps hard links and permissions, since one that
  does not holds each scan and each file of a page twice ([Backup](#backup)), and what it does when a file's change
  time moves, since the first start gives every file of a page a second name and makes it read-only, which moves
  that time once: a tool that watches it reads the whole library again;
- **what writes into a document's folder:** a person, an agent or a tool that writes into the files of `scans/`,
  `pages/`, `images/` or `ocr/` is refused once they are read-only. A text edited in a file of `pages/` before the
  update is kept, since the first start takes that file as it is into `.store/`; after it, a file put in place of
  that one no longer changes `document.md`, which takes the text of each page from `.store/` ([Output](#output)).

The deployment reports its success before the first start has taken the library into `.store/`: that check goes on in
the background, and the line `store reconciled in` of the api's log ends it ([Output](#output)).

A rollback to a release from before `.store/` keeps working on the library as the newer release left it: to that
release a hard link is a regular file, so it finds every page, assembles every document and writes a document's folder
as it always did. It never looks into `.store/`, which stays as it is, and its exports carry the read-only permission
of the pages' files. What then holds:

- **After a new deployment of a release that keeps `.store/`,** each page starts again from the result of its OCR that
  its document's folder shows, whether the older release left that page alone, received it or read it again: that
  result is the page's current one, and the first the database names for it. A result that no page shows any longer,
  made under the newer release before the rollback, is still whole in `.store/`, and the database does not name it:
  its folder counts among those of the line `store reconciled in` ([Output](#output)). A page read again under the
  newer release before the rollback keeps that newer text, with the page numbers and the rotation of the restored
  database, until it is read again.
- **A page or a document deleted under the older release** keeps its scan and every result of its OCR in `.store/`,
  which the database does not name either: emptying the trash does not free their place on the disk.
- **To stay on the older release for good,** the files of `scans/`, `pages/`, `images/` and `ocr/` stay read-only
  until their owner changes their permission. `.store/` can be removed without touching a document's folder, since
  each file there keeps its content under its own name: what goes with `.store/` is the earlier results of the pages.

A release whose notes say so needs a new OCR sandbox, which `--new-sandbox` installs:

```bash
scripts/deploy.sh --dry-run --new-sandbox   # checks, among them SANDBOX_DIR and 36 GiB free next to it
scripts/deploy.sh --apk --new-sandbox
```

`SANDBOX_DIR` must hold a sandbox, or nothing, since the restart moves it whole. It must not be or contain `DATA_DIR`,
may lie inside it only as `DATA_DIR/sandbox`, and must be, contain or lie inside none of `LIBRARY_DIR`, `ANDROID_DIR`,
`ANDROID_KEYSTORE_DIR` and the checkout. It also builds the sandbox's setup image, the only one with uv and the
installer, and installs the new sandbox into `SANDBOX_DIR.new` before the backup, for about an hour (about 16 GB of
downloads), while production keeps running. During that hour `:latest` already names the new images: do not run
`scripts/prod.sh compose up` until the deployment ends. It then checks the new image against the new sandbox, and at the
restart stops `ocr` and renames the running sandbox `SANDBOX_DIR.replaced-<time>` and the new one `SANDBOX_DIR`.

- **If it fails before the restart,** production is unchanged. Read the installation's log,
  `cat -v SANDBOX_DIR.new/setup.log` (`cat -v` shows the control characters a downloaded package may print instead of
  passing them to the terminal), which the deployment shows only when it is a regular file: the installation writes it,
  and a link there would show a file of the host. Then remove `SANDBOX_DIR.new` before trying again.
- **If it fails after the restart,** run the commands it prints: they stop the services, put the replaced sandbox back
  (`mv -T`), the previous images and the state, and restart them.
- **To go back to the replaced sandbox** once the deployment succeeded, run the commands it prints: they stop `ocr`,
  rename the two sandboxes (`mv -T`), and deploy the previous release again on the replaced sandbox: check out its tag
  with `git checkout`, then run `scripts/deploy.sh --allow-downgrade`.
- **Once the new sandbox works,** read a page, then remove the replaced sandbox when going back is no longer wanted
  (`rm -rf SANDBOX_DIR.replaced-<time>`, which the deployment prints): the scripts never delete a sandbox.

A rehearsal on the development stack (`scripts/dev-env.sh --own-sandbox`, then
`SCANMYLIB_DEPLOY_REHEARSAL=scanmylib-dev scripts/deploy.sh --new-sandbox`) installs with the dependencies as they
resolve that day: production's installation, on another day, may resolve others, which the checks of the deployment and
a first page then judge.

`VERSION` is the version of both the PC side and the app (shown in the web UI and in the app's connection check). The
app's version code is derived from it, so a new app always installs over the previous one.

## Development

Changes are made on branches, each in its own worktree under `.claude/worktrees/` (ignored by git), next to a running
installation and without touching it:

```bash
cd ~/Dev/scanmylib
git fetch origin
git worktree add --no-track -b feat/my-change .claude/worktrees/my-change origin/main
cd .claude/worktrees/my-change
scripts/dev-env.sh        # .env of the development stack
scripts/dev.sh up         # api + fake OCR; scripts/dev.sh up --real-ocr for the real one
scripts/e2e_test.py page1.jpg page2.jpg   # end-to-end test, acting like the phone
scripts/build-apk.sh      # the "ScanMyLib (dev)" app
scripts/dev.sh down
```

The development stack has its own web UI (`http://localhost:8770`), its own data and test library (production's
`DATA_DIR` followed by `-dev`), and its own app, "ScanMyLib (dev)" with an orange icon, tagged "dev" where the phone
themes its icons, which installs next to the production app from the Pairing tab of the development web UI. Its first
app build downloads its own Android toolchain. The fake OCR answers instantly with sample pages; the real one
(`--real-ocr`) runs a second engine next to production's (~4.4 GB of VRAM while it works), on production's sandbox,
read-only. `scripts/dev-env.sh --own-sandbox` gives the stack a sandbox of its own instead, `DATA_DIR/sandbox` (created
empty, and mounted read-only too), where a new sandbox is installed and tested without production's, and makes
`scripts/dev.sh up` start the real engine on it; to start from production's, copy it there first
(`cp -a --reflink=auto <production's SANDBOX_DIR>/. <DATA_DIR>/sandbox/`). `scripts/dev-env.sh` without the option goes
back to production's sandbox and the fake OCR. One development stack runs at a time. Development builds are versioned
from git, after the last release: `0.2.4-dev.27+g1a2b3c4d5e6f` is 27 commits after `v0.2.3`, and the development app's
version code is the time of its build, so that each build installs over the previous one, whatever its branch.

In a worktree, `scripts/dev.sh` replaces `docker compose` (`scripts/dev.sh build ocr`, `scripts/dev.sh compose exec api
sh`…): it refuses any setting that would reach production or leave the stack's own `DATA_DIR`, and the docker compose
commands and options that could (`cp`, `run -v`, `exec --privileged`…). The guards and their limits are described in
[`docs/SECURITY.md`](docs/SECURITY.md). The repository's rules are in [`.agents/rules/`](.agents/rules/),
indexed in [`AGENTS.md`](AGENTS.md), the manual of the AI agents that work here, which Claude Code, Codex and
Antigravity share. A rehearsal of a deployment, on a throwaway stack, is described in the header of
`scripts/deploy.sh`.

`scripts/check.sh` is the gate, and runs its areas in this order: `lint`, the formatters, linters and type checker of
every language (Ruff and mypy for the Python, ShellCheck and shfmt for the shell scripts, Biome and tsc for the web UI,
with i18next-cli's checks of its translation catalogs, zizmor for the workflows); `scripts`, the unit tests of the scripts, on the host's `python3`; then, in throwaway containers,
`web`, the web UI's build, into a throwaway directory, and its unit tests, `server`, the api's tests, `api-image`,
the api's runtime image, built as production runs it and searched without network for Node, `node_modules` and the
web UI's sources, package files and lockfile, `ocr`, the OCR sandbox's unit tests, without models, and
`android`, the app's tests, lint and ktlint; and last `integration`, the integration tests of the scripts, on the host's
`python3` (`scripts/check.sh server web` checks those areas only). `scripts/check.sh --fix` formats the code and applies
the linters' safe fixes: ktlint to the app in place, the other formatters to the files git tracks in `server/`, `ocr/`,
`scripts/` and `.agents/skills/`, but the script copied from a template, which is kept as it ships, after i18next-cli
has written the web UI's catalogs from its code; read `git diff`
before running what it changed. Each commit of a pull request passes the areas that read what it changes
(`scripts/check.sh --last-commit`), and every pull request runs the whole gate in the continuous integration
(`.github/workflows/ci.yml`, one job per area). Pull requests are merged when it is green. `scripts/check.sh
--last-commit` skips a `fixup!`, `amend!` or `squash!` commit, which is checked once folded into its commit, and a
commit whose files and whose parent's files already passed on a clean working tree, which it records in the common git
directory of the repository: after a change outside the repository that the checks depend on, such as a new base image,
`python3` or Android SDK, or to an ignored file that they read, such as a worktree's `.env` or
`android/local.properties`, clear the record with `rm -f "$(git rev-parse --git-common-dir)/passed-commit-check"`.

Every Monday, and on a push to `main` that changes what it scans, `.github/workflows/vulnerability-scan.yml` runs
Google's OSV-Scanner on what Dependabot cannot see: the OCR sandbox's environments, resolved as a new installation would
resolve them that day, and the uv that installs them, the packages of the api's image and of the image the sandbox runs,
and the locks of the gate's Python tools and of the app's libraries, and, beside Dependabot, the web UI's pnpm lockfile.
Its results appear in the repository's Security
tab, under Code scanning, next to the Dependabot alerts, and `gh workflow run vulnerability-scan.yml` runs it at any
time. It reports and never blocks a pull request.

The tools of the gate are pinned. `scripts/lint/requirements.lock`, the Python tools with their hashes, is regenerated
from `scripts/lint/requirements.in` in a container:

```bash
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD/scripts/lint:/work" -w /work \
    python:3.12-slim-trixie sh -c 'pip install --quiet --target /tmp/uv uv==0.13.0 && /tmp/uv/bin/uv pip compile \
    requirements.in --generate-hashes --python-version 3.12 --no-header -o requirements.lock'
```

The web UI's dependencies and tools are managed by pnpm 12.17.0 on Node.js 26, both pinned in
`scripts/lint/Dockerfile.web`, whose image the `lint` and `web` areas build, and in `server/Dockerfile`, whose stages
build the web UI into the api's image (`scripts/tests/test_web_toolchain_pins.py` fails when the two Dockerfiles, or
the `packageManager` of `server/scanmylib/web/package.json`, disagree): pnpm installs them from
`server/scanmylib/web/pnpm-lock.yaml` under the guards of `server/scanmylib/web/pnpm-workspace.yaml`, which run no
package's install script and refuse a version published less than seven days ago, a trust downgrade and an indirect
dependency from a Git repository or a tarball URL. After a change to `server/scanmylib/web/package.json`, the lockfile
is regenerated in a container of that image's `pnpm` stage, which resolves with the network under the same guards, runs
no package's code and writes nothing but the lockfile, through its standard output:

```bash
docker build --target pnpm --tag scanmylib-pnpm - < scripts/lint/Dockerfile.web
docker run --rm --user "$(id -u):$(id -g)" --read-only --cap-drop ALL --security-opt no-new-privileges:true \
    --tmpfs /tmp -e HOME=/tmp -v "$PWD/server/scanmylib/web:/web:ro" -w /tmp scanmylib-pnpm sh -c 'mkdir work \
    && cd work && cp /web/package.json /web/pnpm-workspace.yaml /web/pnpm-lock.yaml . \
    && pnpm install --lockfile-only >&2 && cat pnpm-lock.yaml' > pnpm-lock.yaml.new \
    && mv pnpm-lock.yaml.new server/scanmylib/web/pnpm-lock.yaml
```

## Releasing

Pull requests never change `VERSION`. A release is a pull request of its own, `chore(release): X.Y.Z`, prepared in a
worktree on `main`:

```bash
cd ~/Dev/scanmylib
git fetch --prune --tags origin
git worktree add --detach .claude/worktrees/release-next origin/main
cd .claude/worktrees/release-next
scripts/dev-env.sh            # the development stack's .env, for the sandbox's tests below
scripts/release.py            # the next version, why, and the draft of its section of CHANGELOG.md
git switch -c release/v0.4.0  # the branch of the version it proposes, 0.4.0 here, and its worktree:
git -C ~/Dev/scanmylib worktree move .claude/worktrees/release-next .claude/worktrees/release-v0.4.0
cd ~/Dev/scanmylib/.claude/worktrees/release-v0.4.0
scripts/release.py --commit   # writes VERSION and that section, and commits them
scripts/release.py --description   # the pull request's description: what merging does, then the notes
git push --set-upstream origin release/v0.4.0
```

Before `scripts/release.py`, the OCR sandbox's unit tests that need its engine's environment, which CI does not have,
run in that worktree, with the command of `.agents/skills/running-tests/SKILL.md` > A change under `ocr/`: a release
whose tests fail goes no further.

`scripts/release.py` reads the Conventional Commits since the last release: a major release for breaking changes (a
minor one before 1.0), else a minor release for features, a patch otherwise (`--bump` chooses another). The section of
[`CHANGELOG.md`](CHANGELOG.md) is drafted from them, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
format, and edited in the pull request: by amending its commit, or with commits that change `CHANGELOG.md` only. Merge
nothing else while it is open. Once it is merged, `.github/workflows/release.yml` tags `vX.Y.Z` on its release commit
(or on the last edit of its notes right after it; later commits belong to the next release) and publishes a GitHub
release with that section as its notes. If a feature, fix or breaking change was merged in between, the notes miss it:
the workflow publishes nothing and says so, and `scripts/release.py`, run again on `main`, completes the release with
it in a new pull request. With an AI agent, the release skill (`.agents/skills/release/`) runs these steps, and merges
the release pull request itself when `.agents/rules/releases.md` allows it.

## Technical documentation

- [`docs/foundations.md`](docs/foundations.md): the design of the project and its reasons
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): components, data flow, file layout, page ordering algorithm
- [`docs/API.md`](docs/API.md): HTTP API used by the app and the web UI
- [`docs/OCR_SANDBOX.md`](docs/OCR_SANDBOX.md): protocol between the api and the sandbox
- [`docs/SECURITY.md`](docs/SECURITY.md): threat model and guarantees

## Credits

[`CREDITS.md`](CREDITS.md) lists the external work ScanMyLib reuses: the libraries of the api, the web UI and
the app, the OCR engine and its models, and the development tools, with their terms.

## License

ScanMyLib is released under the MIT License: see [`LICENSE`](LICENSE).
