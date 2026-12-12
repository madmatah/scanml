---
paths:
  - "ocr/**"
  - "compose.yaml"
  - "**/Dockerfile"
  - ".env.example"
  - "scripts/**"
  - ".agents/skills/running-tests/SKILL.md"
  - "server/scanmylib/application/ocr_loop.py"
  - "server/scanmylib/application/ocr_engine.py"
  - "server/scanmylib/adapters/ocr_sandbox/**"
  - "server/scanmylib/adapters/pillow_images.py"
  - "server/scanmylib/adapters/http_api/preview.py"
  - "server/scanmylib/adapters/http_api/reading_comparison.py"
  - "server/scanmylib/domain/assemble.py"
  - "server/scanmylib/domain/text_differences.py"
  - "server/scanmylib/devtools/**"
  - "android/app/src/main/AndroidManifest.xml"
  - ".github/workflows/vulnerability-scan.yml"
---

# Isolation

The user's account holds many secrets, the OCR stack (PaddlePaddle, PaddleOCR, vLLM and model code) is untrusted, and
production runs next to the development stack on the same machine. These rules keep each of them in its place.

## The OCR sandbox

- **The `ocr` service stays isolated:** `network_mode: none`, a read-only root filesystem, no capabilities,
  `no-new-privileges`, a non-root user, and no host mount besides the read-only `SANDBOX_DIR`, the socket directory and
  its cache directory. `scripts/verify-sandbox.sh` must pass on it.
- **The sandbox's image keeps that isolation wherever a script or a procedure starts it outside the service,** apart
  from `ocr-setup`, which "Untrusted components are downloaded only by the `ocr-setup` container" allows: such a
  container, like the run of the sandbox's tests in the `running-tests` skill and in `scripts/check.sh`, and the check
  of a sandbox before a deployment's restart, has no network (`--network none`), a read-only root filesystem, with a
  tmpfs for what it must write such as `/tmp`, no capabilities (`--cap-drop ALL`), `no-new-privileges`, a non-root
  user, and no host mount besides a sandbox directory, read-only, the code it runs, read-only, and a working directory
  of its own, never the library or production's state. It may use the GPU through CDI only (`nvidia.com/gpu=all`), as
  the service does.
- **Untrusted components are downloaded only by the `ocr-setup` container,** pinned by version or commit, and no Paddle
  code runs with network access. `ocr-setup` writes a sandbox through `SANDBOX_SETUP_DIR`, which only production's
  `.env` sets, for the first installation, or the temporary copy of a stack's `.env` with which
  `scripts/deploy.sh --new-sandbox` installs a new sandbox next to the running one, `SANDBOX_DIR.new`: in a rehearsal,
  that copy passes the isolation checks of a development stack, so the new sandbox lies inside the stack's own
  `DATA_DIR`. Every other container mounts a sandbox read-only. On GitHub's runners, outside the user's machine, the
  vulnerability scan (`.github/workflows/vulnerability-scan.yml`) also resolves the requirements of the Paddle and vLLM
  engines, without installing them:
  - it resolves them in a container of the Python image, never of the sandbox's: read-only, without capabilities or
    privilege escalation (`--cap-drop ALL`, `no-new-privileges`), as a non-root user, in a job that holds no token that
    writes, with no host mount but the read-only requirements and a work directory that the runner never reads back;
    the runner writes the resolution's standard output into the uploaded results itself, and the scanner writes only
    into a scratch directory of its own, outside the upload, so that the build code can plant no file or link in what
    the run uploads;
  - it runs none of their code but the build code of a source distribution whose metadata it must build, as `ocr-setup`
    would;
  - it builds the sandbox's image only to read its packages, and never starts it.
- **Everything the sandbox returns is untrusted data:** its sizes, names, HTML and Markdown. The api checks every size
  and count against its limits, names every file it writes itself, re-encodes images with Pillow, sanitizes the Markdown
  before writing it, renders HTML through its allowlist sanitizer, and serves the web UI with a strict Content Security
  Policy. A change to what the api reads from the sandbox keeps each of these checks.
- **No text of the sandbox reaches a terminal as it is:** a terminal acts on the control sequences it prints, such as
  OSC 52, which writes the clipboard, and every process of the sandbox runs as the same user, so a process that runs
  its own code there can write to the output of any other one whose descriptors it may open in `/proc`:
  - a command run in the `ocr` service gets no terminal (`docker exec` without `-t`, `docker compose exec -T`), and its
    output, its error output included, is discarded or passes through `cat -v`;
  - the processes that hold the container's output, its log, are not dumpable (`prctl(PR_SET_DUMPABLE, 0)`), so that
    no other process of the sandbox can open their descriptors: the sandbox's own init, which the image runs in place
    of Docker's (`init: true`), and the supervisor, whose children never hold that output;
  - the supervisor escapes every character that is not printable in what it relays of its children and in the error
    texts it quotes from them.

## Containers and the host

- **Nothing that the repository runs needs a host install:** builds, tests and tools run in Docker containers, and the
  scripts use only Bash, git, curl, the docker CLI, the standard library of the host's `python3`, the GitHub CLI (`gh`)
  for the pull requests and the cleanup of their screenshots, and the tools of the base system, such as coreutils,
  findutils, util-linux, iproute2, grep, sed, awk, tar, gzip, openssl and getent.
- **No container mounts the home directory or a secret,** apart from the signing container of `scripts/build-apk.sh`,
  which mounts the signing key read-only, without network, and signs nothing but the variant's application id with the
  versionCode the script gave the build.

## Development stacks and production

- **A stack's settings come from its `.env` only:** the scripts read them in the strict format of
  `scripts/lib/stack.py`, and run docker compose with that `.env` and nothing else, so that a variable of the caller's
  shell never changes a stack. The one exception is `scripts/build-apk.sh` without a `.env`, which runs only in CI
  (`CI=true` or `GITHUB_ACTIONS=true`), never signs, and refuses production's directories and the home directory but
  GitHub's `RUNNER_TEMP`.
- **Every stack but production's is checked by `scripts/lib/stack.py` before docker compose runs it:** its `.env` in the
  strict format, and what docker compose resolves for it, every profile included, against what production owns (its
  project, images, ports and host paths) and against the allowlists of service and build settings and of compose
  commands. A script that starts, builds or changes such a stack goes through these checks.
- **Production is operated by hand only through `scripts/prod.sh compose`,** whose allowlist of compose commands
  (`scripts/lib/stack.py check-compose-command --production`) refuses builds, one-off containers and the commands that
  copy or push out of a stack: production changes only through `scripts/deploy.sh`. `scripts/deploy.sh` and
  `scripts/setup.sh`, which build and change production, run docker compose with production's `.env` only, or, for the
  `ocr-setup` of `scripts/deploy.sh --new-sandbox`, a temporary copy of it that changes only `SANDBOX_SETUP_DIR`,
  written by `scripts/lib/stack.py env --set`.
- **A setting that a change needs goes into the allowlist of `scripts/lib/stack.py` in the same pull request,** with the
  reason it is safe, and a test of `scripts/tests/` that shows what it allows.
- **A development stack writes only inside its own `DATA_DIR`,** and reads production's OCR models and signing key
  read-only, nothing else of production's. A sandbox of its own (`scripts/dev-env.sh --own-sandbox`) lies inside that
  `DATA_DIR`, and its services mount it read-only, as they would mount production's. That `DATA_DIR` lies outside the
  system directories and the home directory, and neither is nor contains `/tmp`; every other host path the stack uses
  lies inside it.
- **The dev app keeps its own application id,** `fr.scanmylib.dev`, so that it installs next to the production app and a
  build of a branch never replaces it.
- **The production app trusts nothing on its signature:** no signature-level permission, no exported component protected
  by one, no `sharedUserId`. The dev app is signed with the same key, and could use any of them; revisit the shared key
  before adding one.
