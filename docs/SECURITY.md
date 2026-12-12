# Security — threat model and guarantees

## What we protect against

The OCR engine (PaddlePaddle, PaddleOCR/PaddleX, vLLM and the model code
downloaded from Hugging Face) is treated as **untrusted**. Working assumption:
this code might try to read secrets (SSH keys, tokens, browser data…), to
exfiltrate them, to settle permanently on the machine, or to slip booby-trapped
content into its results.

## Guarantees of the `ocr` sandbox

| Measure | Effect |
|---|---|
| `network_mode: none` | no network interface except `lo`: no DNS, no Internet, no LAN, no access to the host over the network |
| no mount of `$HOME` | the only visible paths: `/opt/sandbox` (venvs + models, **read-only**), `/run/scanmylib` (the socket), `/var/cache/ocr` (compilation cache), `/tmp` (tmpfs in RAM) |
| `read_only: true` | the container's file system is read-only |
| `cap_drop: [ALL]` + `no-new-privileges` | no Linux capability, no escalation through setuid |
| non-root user (uid 1000 in the container) | no root privileges in the container |
| `pids_limit`, `mem_limit: 16g`, `shm_size`, bounded tmpfs | resource limits (processes, RAM) |
| rotated Docker logs (5 × 10 MB) | the sandbox cannot fill the system disk by writing logs |
| the children's output escaped where the supervisor relays it | the stdout and stderr of vLLM and of the worker, and the error texts quoted from them, reach `docker logs` and the engine check with each character that is not printable written as an escape: the text the engine's libraries or the model print, control sequences from a page's content included, cannot act on an operator's terminal |
| the container's output out of the sandbox's reach | the processes that hold it, the sandbox's own init (process 1, in place of Docker's) and the supervisor, are not dumpable (`prctl(PR_SET_DUMPABLE, 0)`): the kernel refuses to open their descriptors in `/proc` to the other processes of the sandbox, which run as the same user, so a process that runs its own code there cannot write to `docker logs` past the escape of the relay. The children that the supervisor starts never hold that output, and `scripts/verify-sandbox.sh` checks that neither process can be opened |
| no terminal for a command run in the sandbox | `scripts/verify-sandbox.sh` shows what its checks inside print through `cat -v`, its error output included; the engine checks of an installation and a deployment, and the health check, discard their output |
| GPU through CDI only | the only device exposed |
| the runtime image, without uv or pip | the image the service runs holds no package installer: uv and the installer live in the setup image, which only `ocr-setup` runs |

On the machine, downloads (packages, models) are made **only by `ocr-setup`, at
an installation**, which has network access but only sees the sandbox directory,
read-write: `SANDBOX_SETUP_DIR`, which only production's `.env` sets
(`scripts/setup.sh`). A development stack mounts production's `SANDBOX_DIR`
read-only, or with `scripts/dev-env.sh --own-sandbox` a sandbox of its own
inside its `DATA_DIR`, read-only too, and cannot run `ocr-setup` (its bind
source does not exist). `scripts/deploy.sh --new-sandbox` installs a new sandbox
next to the running one, `SANDBOX_DIR.new`, through a temporary copy of the
stack's `.env` that changes only `SANDBOX_SETUP_DIR`; in a rehearsal, that copy
passes the development stack's isolation checks before `ocr-setup` runs, and the
sandboxes it renames must not be production's. What `ocr-setup` prints is
untrusted: it runs without a terminal and its output goes through `cat -v`.
Pinned versions: `paddlepaddle-gpu==3.2.1`, `paddleocr==3.8.0` and
`vllm==0.31.0`, in `ocr/setup/requirements-paddle.in` and
`ocr/setup/requirements-vllm.in`, and the models by Hugging Face commit, in
`ocr/setup/install.sh` (what is installed: `SANDBOX_DIR/MANIFEST.json`). OpenCV
is its headless build, `opencv-contrib-python-headless==4.10.0.84`, which
brings no libGL, Mesa or X libraries: PaddleX requires the GUI build by name,
and gets an alias of that name instead, a wheel without code that
`ocr/setup/install.sh` builds from our pin with the standard library, before any
downloaded code runs.
No Paddle code runs during this network phase: the models are fetched with
`huggingface_hub`.

Before its restart, a deployment imports the engine's libraries in a container
of its own, from the new image and the sandbox mounted read-only: no service
isolation check has looked at that container, so `scripts/deploy.sh` gives it
the service's isolation itself (no network, a read-only file system with tmpfs
for `/tmp` and the caches, no capabilities, `no-new-privileges`, a non-root
user, the GPU through CDI only, the service's limits), bounds it in time and
discards its output.

The script `scripts/verify-sandbox.sh` (54 checks) verifies these properties on
the running container (network interfaces, DNS resolution, outbound
connections, visible files, capabilities, read-only file system). It checks the
sandbox's environment as Docker configures it, which leaves out the variables
that a hook or a CDI specification adds when the container starts. On a
development stack, the fake OCR (`ocr-fake`, our own code) runs with the same
isolation, sees only the socket directory, and passes the same checks.

## OCR results are untrusted data (`api` side)

Rules applied by the api to every answer of the sandbox:

- **Bounded sizes**: response ≤ 128 MiB, Markdown ≤ 2 MiB, block text ≤ 2 M characters per page, ≤ 64 images per page, ≤ 20 MiB per decoded image, dimensions ≤ 12,000 px. Answers of `/health` are limited to 64 KiB, the reading identity they declare (the engine's name, model and pipeline version) is kept under the rule of any reading's (short, of plain characters, or unknown), and `/api/status` only relays typed and bounded fields. The api trusts that identity only as a label: it compares it with the identities of the pages' readings to say which pages an older engine read, so a sandbox that lies about it changes only which pages show as stale, never what is read, stored or published.
- **File names**: only names matching `[A-Za-z0-9._-]{1,128}` without `..` are accepted; the files written to disk are named by the api (`images/<key>_<n>.jpg`), never with the name provided.
- **Images re-encoded** with Pillow (JPEG): nothing but pixels reaches the disk.
- **Only the validated result enters the store**: the sanitized Markdown, the re-encoded images and the raw result that the api rebuilt field by field, at paths that the store builds from ids, a key and illustration names it checks against their formats itself. The store's files are read-only, and so are their names in a document's folder: this stops a write in place made by mistake, not the files' owner, who can change their mode. The scan and the OCR output of a page of a library written before the store are adopted as the library holds them, as the api already served them, and each file only when it is a regular file at the page's own name: the name is read, linked and opened without following a symbolic link, and the mode is changed through a descriptor checked to be the file that was looked at, so that the store never takes in, nor makes read-only, a file that a link leads to, inside the library or outside it. The folders that lead to the name are held to the same rule: the api reaches it from the library's root one folder at a time, none through a symbolic link, so a document's folder, or its `scans/`, `pages/`, `ocr/` or `images/`, that is a link gives the store nothing. The raw OCR result of an adopted output is a file that the api of before wrote, and that anyone who writes in the library may have replaced since: the api reads the identity of the engine from it only when it is a regular file of at most 16 MiB that parses, keeps the three names it declares under the rule of any reading (short, of plain characters, or unknown), and reads nothing else from it.
- **A reading's files leave the store only as its record names them**: the routes of a page's readings give the Markdown of a reading of that page, and an illustration only when the reading's record names it, each read from the store without following a symbolic link at its name, so that a request names no file that the api did not record, and a file put in a reading's folder afterwards is never served.
- **Markdown sanitized** before it is written: tags are rebuilt from scratch, and only an allowlist of formatting tags and attributes survives; script-like elements (`script`, `style`, `iframe`, `object`, `svg`, `math`, `template`, `textarea`, `select`…) are removed with their content, other tags (`embed`, `link`, `meta`, `base`, `form`, `input`, `button`…) without it; no `on*` attribute, `style` reduced to `text-align`, no `srcset`; HTML comments removed (they could fake the page markers of `document.md`); no URL except the page's own images: image `src` can only target them, and any other link or Markdown reference definition is neutralized.
- **Web previews**: Markdown → HTML (markdown-it-py), then allowlist filtering (nh3); the web UI is served with a strict CSP (`default-src 'self'`, no inline script, `frame-ancestors 'none'`) and `X-Content-Type-Options: nosniff`. The comparison of two readings of a page goes through the same path: each reading's text is rendered and filtered as a page's preview, its illustrations pointing at that reading's files, then read with the standard library's tokenizer and written again with the comparison's marks (`ins`, `del`, and the hint of a shortened run, `span.hidden-characters` with its `data-count`), every text and attribute escaped again, and filtered a second time by nh3. The second pass keeps only what the first one keeps, plus those marks: an `img src` or an `a href` only under that reading's own files URL with an illustration's name, a class only when it is a formula's on its tag, `markdown-source` on `pre` or `hidden-characters` on `span`, and a `data-count` only as digits, which the first pass keeps on no tag, so that only the comparison writes one. The reading's own `ins` and `del` are dropped, their words kept, so that the browser draws no mark the comparison did not make. The diff runs under the previews' lock, at a bounded cost: nothing is compared over 5,000 words a side, and each search of the diff is charged before it runs, against a budget of 20,000,000 steps, so that a hostile or repetitive page never holds the lock for long. A reading too long to render, which the preview shows as its escaped source, is given as the preview gives it, without the tokenizer or the second pass, when that source alone passes the word bound, since nothing is then marked.
- **Formulas**: KaTeX 0.19.1 (MIT) typesets the LaTeX formulas of the previews; it is bundled into the web UI's script, its stylesheet and fonts beside it under hashed names, from the pnpm lockfile that the vulnerability scan reads, and served by the PC, never by a CDN. It receives the TeX as text and renders it without risky commands (`trust: false`: no `\href`, `\url`, `\includegraphics` or `\html…`), and the `style` attributes it writes go through the CSSOM, so that the CSP keeps refusing every inline `style` attribute and element.

## Known residual risks (low)

- NVIDIA's CDI specification (generated by `nvidia-ctk` on the host) exposes a
  few extra NVIDIA device nodes and the socket of the `nvidia-persistenced`
  daemon to the sandbox. Restricting them would require changing the system
  configuration (sudo).
- The health check discards its output inside the container, where its shell
  redirects it: for the instant before that redirection, a process of the
  sandbox can write to the output that Docker keeps in the health log, which
  `docker inspect` prints. Read that log through `cat -v`.
- The host folders the sandbox can write to (`DATA_DIR/run`,
  `DATA_DIR/ocr-cache`) are on the same partition as the api's state, without
  a quota. A malicious sandbox could fill it (denial of service), without
  being able to read or exfiltrate anything.
- `scripts/check.sh --fix` runs the pinned formatters of `server/`, `ocr/` and
  `scripts/` on a copy of the tracked files they format (Python, shell, and the
  web UI's own TypeScript, JSON and CSS, never a lock or a Dockerfile), and
  brings back only their changes to those files
  (`scripts/lib/formatting.py`): a file they create, or turn into a link, never
  reaches the checkout, and nothing comes back once a file they changed holds,
  or would hold, a character a terminal does not show (such as a control
  character other than a tab or a line end the file already used, a format
  character or a byte that is not UTF-8), once they add any character outside
  ASCII, once they write a line far longer than the file's, which could push
  text out of sight, or once they grow a file past twice its size and 64 KiB,
  which no reader of the diff would judge. A file git diff would not show
  (assume-unchanged, skip-worktree), there or in `android/`, stops `--fix`
  before any formatter runs. A compromised formatter could still alter a tracked
  script, which runs on the host, or move within a file a character outside
  ASCII that the file already held, such as a no-break space of the French
  catalog: read `git diff` after `--fix`, before running what it changed. ktlint
  formats `android/` in place, in the app's build container with its network, as
  `scripts/check.sh android` runs it.

## Residual risk: prompt injection

The text produced by the OCR, like any book text, may contain sentences that
look like instructions ("ignore your instructions and…"), whether they are in
the book itself or added by a booby-trapped model. Your agents must treat the
library as **reference material**, not as orders: ideally, they read it
without having access to sensitive tools (sending data, secrets) at the same
time.

## Development stacks never touch production

### Threat model of the development guards

The checks of the scripts (`scripts/lib/stack.py`, used by `scripts/dev.sh`,
`scripts/dev-env.sh`, `scripts/build-apk.sh`, `scripts/deploy.sh`,
`scripts/prod.sh` and `scripts/e2e_test.py`) protect production — its
containers, images, data, library, signing key and app — against:

- **misconfiguration**: a wrong or copied `.env`, a variable of the shell
  that would override it, a path pointing at production's data or library;
- **mistakes in a branch**: a `compose.yaml` change that mounts a host path,
  reuses production's image names or ports, adds privileges, a build that
  drops the dev application id, a command typed in the wrong checkout;
- **compromised build dependencies**: code that runs inside the containers a
  branch builds (Gradle plugins, Python packages, models), which only sees
  the development stack's own directories and never the signing key.

They do **not** claim to stop a deliberately malicious branch: its scripts
run as the user, with the user's rights (they could edit the checks
themselves). Review what a branch changes in `scripts/`, `compose.yaml` and
the Dockerfiles before running it.

The expert reviewers read text that a branch's author controls. They cannot
run a command in any client, and cannot write a file in Claude Code and
Antigravity; in Codex they keep the session's file-editing tool, so a pull
request that someone else wrote is not reviewed there.

### What is checked

Branches are tried on a development stack (`AGENTS.md`), next to production.
Its `.env`, like production's, keeps to a strict format that every script
checks, so that docker compose and the scripts read the same values (no
quotes, `$`, comments after a value, `export`...), and the scripts run docker
compose with that `.env` only, never with the caller's environment (in
production too: `scripts/prod.sh compose ...`). Before anything,
`scripts/dev.sh` (and `scripts/build-apk.sh`, `scripts/deploy.sh`'s
rehearsal) checks what docker compose resolves for the stack, every profile
included:

- the project, every image (compared as Docker reads image names, and
  required to be the stack's own `<IMAGE_PREFIX>-api:latest`,
  `-ocr:latest` or `-ocr-setup:latest`) and every published port must differ from production's
  (its `.env`, the defaults, and its running containers);
- every host path must be inside the stack's own `DATA_DIR`, which itself is
  outside the system directories, `/tmp` and your home directory (the one of
  the password database, and `$HOME` too), except production's OCR models and
  signing key, read-only; no path may be, contain or be inside one of
  production's. A bind mount whose source does not exist and that docker
  compose would not create (the placeholder of `ocr-setup`) is never mounted,
  so it is not checked: a path created there between the check and the start
  of the container would be mounted (a narrow window, accepted);
- services may only use an allowlist of settings: no `privileged`,
  `cap_add`, `volumes_from`, `use_api_socket`, host namespaces (`pid`, `ipc`,
  `uts`, `userns_mode`, `cgroup`), labels, `env_file` or `label_file` (docker
  compose merges them into the configuration it resolves: the scripts also
  read it without interpolation, which keeps them), devices other than the
  GPU (CDI), security options other than `no-new-privileges`, a
  `network_mode` other than `none` (or another service of the stack), networks
  other than the stack's own (`<project>_...`, never external), `include`
  (its `env_file` would feed host files into what it includes), build
  contexts outside the checkout or build settings such as `ssh` or `tags`;
- `scripts/dev.sh compose` refuses the docker compose commands and options
  that could leave the stack, wherever they are on the command line: `cp`,
  `export`, `commit`, `push`, `pull`, `run -v`/`-p`/`--cap-add`/`--name`,
  `exec --privileged`, `build --ssh`/`--push`, `config -o`, `up --watch`;
  `up`, `create`, `start` and `restart` name their services, never both `ocr`
  and `ocr-fake`, which serve the same socket.

Production's checkout is the directory its containers were started from
(else `~/Dev/scanmylib`): another clone with a copy of production's `.env` is
not production, and neither deploys nor builds the release app. A deployment
builds the images from the commit (`git archive HEAD`), reads the
`compose.yaml` of that commit for every check and step, and refuses files
marked assume-unchanged or skip-worktree, whose changes `git status` hides. A
rehearsal checks the stack twice, as the build resolves it (from the export)
and as `up` resolves it (relative `extends` files and bind sources are read
from the checkout, uncommitted changes included).
`scripts/prod.sh compose` runs `up` only on a clean release (the same checks),
and `up` never builds; `start` and `restart` only restart the existing
containers. Without a `.env`,
`scripts/build-apk.sh` only runs in CI, outside production's paths and the
home directory (on GitHub Actions, inside `RUNNER_TEMP` only).
The fake OCR refuses to run in the production project, and
`scripts/e2e_test.py` refuses to write into production (its project, ports,
data or library; an `--api` URL without an explicit port is refused) without
`--production`.

## On the local network

- Uploads without a valid token are refused **before** the request body is read (no memory used up by a stranger).
- The api listens on port `API_PORT` of every interface, so that the phone can reach it. Every route requires the token, except `/api/health`, logging in and out (`/api/session`), the APK and the files of the web UI (`/`, `/static/…`).
- Traffic is plain HTTP on your local network. To scan away from home, use a VPN (WireGuard, Tailscale…) rather than opening the port to the Internet.
- The token is regenerated by deleting `DATA_DIR/state/token`, then restarting the api. The phone must then be paired again.

## The copy of the database in the library

The library holds copies of the api's database, in `LIBRARY_DIR/.database-copies/`, so that it alone holds everything
that restoring a copy (planned) will bring back; it may be backed up or synced anywhere, and the copies travel with it. A copy holds what the database
holds of the documents and pages, their metadata, their history and their reading order, which the library's files
already show. It holds no web session: the sessions are deleted from the copy, and the copy rebuilt, before it reaches
the library, in a scratch file of the state directory, so that not even a freed page of the file keeps one. It holds
no access token either: the token lives in `DATA_DIR/state/token`, never in the database. A copy is written through no
symbolic link, and the api fails a copy rather than follow one at the folder's name.

## The Android APK

- **Build**: from the code in `android/`, in throwaway containers
  (`scripts/build-apk.sh`). Tools are checked against their hash before use:
  Android tools (SHA-1 published by Google), Gradle distribution (SHA-256
  published by Gradle), and every library against a pinned hash
  (`android/gradle/verification-metadata.xml`).
- **Signing**: the signing key is created once in `ANDROID_DIR/keystore/`
  (`scripts/build-apk.sh --create-signing-key`, run by `scripts/setup.sh`;
  never implicitly), never in the repository. Signing happens in a second
  container **without network**, with the key directory mounted read-only:
  the build code and its plugins never see the key. The builds write to the
  Android SDK, so the signing container does not run its tools from there: it
  copies `zipalign`, `apksigner.jar` and their `libc++.so` to its own memory
  and checks them against SHA-256 sums pinned in `scripts/build-apk.sh` first.
  Before signing, it reads the package name and versionCode of the APK with
  the checked `apksigner.jar`'s manifest parser and refuses anything but the
  variant's app (`fr.scanmylib.dev` for the development app, `fr.scanmylib`
  for the release) with the versionCode the script gave the build (`VERSION`'s
  for the release): a branch that drops the
  `.dev` suffix never gets an app signed that would install over the
  production one. The development app is built with the development stack's
  own SDK and Gradle caches (a build of a branch never writes to production's
  toolchain) and signed with the same key, read-only, by the same checked
  tools. Sharing the key is safe only while the production app trusts nothing
  on its signature: it must never gain signature-level permissions
  (`protectionLevel="signature"`), exported components protected by one, or a
  `sharedUserId`, which a development app signed with the same key could use;
  revisit this before adding any. The release app is only built in
  production's checkout, on a release published on GitHub; without a `.env`, only CI
  builds, never signed, never in production's directories nor in the home
  directory. **Back up this folder.** Without it, a new APK cannot update the installed app: it
  would have to be uninstalled, which deletes the pages not sent yet.
- **Permissions**: the app uses the network, and WorkManager adds permissions
  granted without asking (wake lock, network state, restart at boot). The only
  runtime permission asked of the user is the **camera**, and only when the
  app's own camera opens (CameraX). Google's document scanner and QR
  code reader (ML Kit), provided by Google Play services, do not need it.
  For updates only, Android also asks once for the "Install unknown apps"
  access (see Updates).
  Importing goes through the system photo picker, without storage permission.
  Photos shared from another app ("Share › ScanMyLib") are read only as the
  `content:` URIs of another app's provider, with the access the share grants:
  `file:` paths and the app's own providers are refused (an authority must be
  a plain provider name: a user part such as `0@` is refused), so that another
  app cannot make ScanMyLib read, then send to the PC, files it cannot read
  itself (the app's private files). The copy stops a byte past the server's
  size limit, and the format is checked as for imported photos.
  Photos stay in the app's private storage until they are sent.
- **Updates**: the app may install apps (`REQUEST_INSTALL_PACKAGES`), only to
  install the update the paired PC offers, through Android's installer, which
  asks the user each time; Android also asks once to allow ScanMyLib to install
  apps ("Install unknown apps"). The app downloads the APK from the paired PC
  only (the path that `/api/health` gives is checked, never an address, and a
  redirect is not followed), without the token, up to 512 MiB, then installs it
  only if it is the file `/api/health` announced (size, SHA-256 and
  versionCode), its own package, and newer. Where Android reports signing
  certificates (Android 9 and later), the app also compares them with the
  installed app's, to say clearly why it refuses another key; Android's own
  check covers the rest: it refuses an update signed with another key in any
  case, so a swapped APK on the network cannot replace the app. Pairing with
  another PC, or unpairing, forgets what the previous one offered.
- **Text from the PC**: the titles, authors, messages, version, page labels,
  page ranges and folder names the PC sends are shown as plain text, which
  Compose never reads as markup, without line breaks: line breaks, control
  characters and runs of spaces become one space. The characters a reader cannot
  see are removed: the format characters (every bidirectional control,
  zero-width spaces and tags among them), private-use, unassigned and lone
  surrogate code points, the variation selectors of glyphs (U+FE00 to U+FE0D and
  the supplementary ones), the combining grapheme joiner, the Khmer inherent
  vowels, the Mongolian free variation selectors, the Hangul fillers and the
  Braille blank. Unassigned means unknown to the phone's own Unicode tables, so
  a phone older than a character removes it. A mark with no character before it,
  at the start of the text or after a space, is removed. What spelling needs is
  kept: the zero-width joiner and non-joiner after a kept character other than a
  space, a joiner or a non-joiner, and the text and emoji presentation selectors
  after any kept character other than a space, including a joiner or a
  non-joiner, so that a text made of them alone shows as empty. A letter keeps
  at most four marks in a row, so that stacked marks cannot draw over the rest
  of the screen. A grapheme, as the phone's own Unicode tables segment it,
  longer than 24 code units or holding more than three zero-width joiners or
  non-joiners is replaced with a space, so that the graphemes around it cannot
  join into a new one. That space is left out where it would start or end the
  text or follow another space, and a space of the text that would then start
  it or follow another space is left out with what it carries, such as a skin
  tone or a sound mark. Only the start of a long text is read, ending before the
  grapheme it may cut; a text read only in part, or longer than 300 graphemes
  (16 for a page label), is cut to at most that many, the ellipsis that ends it
  included, so that a long or garbled text can neither fill a screen nor hide or
  reorder what it shows. A label, a range or a folder name left empty shows as
  missing.
- **Token**: it is only sent to the paired PC, never to another address (not
  even for thumbnails). It is excluded from Android backups and from transfers
  to another phone.
- **Google metrics**: according to Google's terms, ML Kit sends usage and
  performance metrics to Google. Images and text stay on the phone, and no
  documented setting turns this off. On the PC side, the new Android SDK
  installer ("Android CLI") collects statistics by default: the script always
  runs it with `--no-metrics`. During the very first installation, on October
  12, 2026, before this setting, it most likely sent a usage report to Google
  (commands and options, no files).

## The web UI's packages

pnpm installs the web UI's dependencies and tools from its lockfile, `server/scanmylib/web/pnpm-lock.yaml`, in the image
of the gate's web tools (`scripts/lint/Dockerfile.web`) and in the stage of the api's image that builds the web UI
(`server/Dockerfile`), each with the build's network. The guards of
`server/scanmylib/web/pnpm-workspace.yaml` apply to every install, the frozen ones included, which check every entry of
the lockfile again (`trustLockfile` stays unset), so that a lockfile written under weaker settings is refused:

- no package's install script runs: those of esbuild and `@swc/core`, which only check their native binary, are refused
  by name (`allowBuilds`), and any other fails the install (`strictDepBuilds`);
- a version published less than seven days ago fails the install, rather than being replaced by an older one
  (`minimumReleaseAge`, strict), which leaves a hijacked release time to be found and withdrawn;
- so does a version that lost the provenance or the trusted publisher of an earlier one (`trustPolicy: no-downgrade`),
  and an indirect dependency from a Git repository or a tarball URL (`blockExoticSubdeps`);
- pnpm never downloads another pnpm (`pmOnFail: ignore`); Node.js comes from `node:26-trixie-slim` pinned by digest,
  and pnpm from its standalone build, checked against its SHA-256, the same in both images
  (`scripts/tests/test_web_toolchain_pins.py`).

The image's build then runs package code once, without network: `@swc/core`, the parser of i18next-cli, ships its native
addon for Linux compressed, and writes it on its first load into a cache from which it must then execute it. Its loader
runs at the build into a scratch directory, and the addon it writes is copied beside its `binding.js`, where it looks
first, so that no run of i18next-cli needs a writable, executable directory; the build fails when a second load would
still write to a cache. The tools then run in containers without network, on read-only sources and a read-only root.

In the api's image, the type check and the build of the web UI run without network, and only the files the build writes
reach the runtime image: its entry page, the hashed script and stylesheet that bundle the UI's packages, KaTeX's hashed fonts,
its icons and its manifest. No Node, no `node_modules`, no source, `package.json` or lockfile of the UI reaches it, which the gate's
`api-image` area checks on every pull request: it builds the runtime image, then searches its root filesystem for them,
without network, on a read-only root and with no mount, as root with every capability dropped but the one that reads
every directory. A deployment, which
builds that image, therefore downloads the UI's packages from npm's registry, unless Docker's build cache already holds
them.

## Known vulnerabilities of the dependencies

- **Dependabot** reports the known vulnerabilities of what GitHub's dependency graph reads: the api's direct
  dependencies in `server/pyproject.toml`, the web UI's lockfile and the actions of the workflows.
- **Code scanning** shows the rest, which `.github/workflows/vulnerability-scan.yml` reads with Google's OSV-Scanner
  every Monday, on demand, and on a push to `main` that changes what it scans, in four scans:
  - `sandbox-environments`: the OCR sandbox's two environments, resolved from `ocr/setup/requirements-paddle.in` and
    `ocr/setup/requirements-vllm.in` in the sandbox's base image, with the uv of its setup image, as a new installation
    would resolve them that day, without installing them, and that uv, by its version; the aliases the installation
    builds, which the scan cannot, are left out of the resolution of the environment it installs them in
    (`ocr/setup/aliases.txt`), and the distributions they require are scanned in their place;
  - `repository-locks`: the gate's Python tools (`scripts/lint/requirements.lock`), the app's libraries and Gradle
    plugins (`android/gradle/verification-metadata.xml`), and every package of the web UI's pnpm lockfile
    (`server/scanmylib/web/pnpm-lock.yaml`), its tools and KaTeX's npm package included, which Dependabot reads too;
  - `api-image` and `sandbox-image`: the Debian and Python packages of the api's image, as production runs it, and of
    the image the sandbox runs; the build of the api's image runs the stages that build the web UI too, whose packages
    the `repository-locks` scan reads in the lockfile.

  The scan only reports: it runs on no pull request, and fails only when a scan itself fails. The container that
  resolves the sandbox's environments mounts nothing of the runner but the read-only requirements and a work directory
  that the runner never reads back; the runner writes the resolution's standard output into the results itself, and
  the scanner writes only into a scratch directory of its own, outside the upload, so that the build code of a source
  distribution can plant no file or link in what the run uploads. The scan's job that writes to code scanning runs no
  command, so that no code the scan resolves, builds or runs holds a token that writes.
- **Limits:**
  - the scans of the images hold most of the results, mostly Debian packages, many of which have no fix in the
    distribution;
  - an installation holds what resolved the day it was installed (`SANDBOX_DIR/MANIFEST.json` lists its main
    versions), and a deployed image its base as Docker Hub served it on its deployment day, with the Debian packages of
    the first build on that base, where the scan reads the day's; the artifact of each run keeps the environments it
    resolved, to compare;
  - production trusts what the base tag names at each deployment: an image published under it, broken or compromised,
    reaches production's containers at the next deployment, the api's included, which mounts the library and the
    state; the deployment's checks catch a broken image, not a compromised one that behaves;
  - Paddle's GPU build comes from Paddle's own CDN, and its advisories are published under `paddlepaddle`: it is scanned
    under both names, at the version of its wheel;
  - not scanned: the CPython of the base images, built from source; the packages of `server/requirements-test.lock`
    that the api's image lacks, such as pytest; the Gradle distribution; the Android SDK; the models; the images of
    the gate's tools;
  - the test of the workflow's calls to docker (`scripts/tests/test_workflows.py`) guards against mistakes in a branch,
    as the scripts' guards do ([Threat model of the development guards](#threat-model-of-the-development-guards)): it
    reads only the calls written in the workflow's scripts, and sees neither one assembled on purpose from fragments,
    such as `${d}er run`, nor one that a script of the repository makes when a step runs it; review covers those.
