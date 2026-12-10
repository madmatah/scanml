---
paths:
  - "server/**"
  - "ocr/**"
  - "android/**"
  - "scripts/**"
---

# Architecture

The project follows Clean Architecture, in four layers, and applies SOLID to functions, types, files and directories.
The api (`server/scanmylib/`), the app (`android/app/src/main/kotlin/fr/scanmylib/`), the web UI
(`server/scanmylib/web/src/`) and the OCR sandbox (`ocr/scanmylib_ocr/`) each follow these rules within their own source
tree. The scripts of `scripts/` are tools: their logic lives in `scripts/lib/`, and they follow the rules of SOLID.

## Layers

- **Four layers, from the inside out:** the domain, the application, the adapters and the composition roots. A source
  file's layer is the directory it lives in: `domain/`, `application/` and `adapters/` of its unit's source tree, with
  the composition roots at its top.
- **Dependencies point inward.** An inner layer never refers to an outer one: no import, no type, no name. The domain
  depends only on the domain, the application on the domain, the adapters on the application and the domain, and the
  composition roots on every layer. A library of plain values that does no I/O and reads no clock may serve any layer.
- **No dependency cycle:** neither between the units nor, inside a unit, between its files, where the language imports
  file by file, as Python and TypeScript do, nor between the app's Kotlin packages, whose files use the names of their
  own package without an import; those of the same layer included. A path that only passes through a package to reach a
  file, as an import of `adapters.sqlite.catalog` passes through `adapters`, is no dependency on that package; using a
  name defined in a file or a package is one.
- **The api reaches the OCR engine only through the sandbox protocol** (`docs/OCR_SANDBOX.md`), behind the application's
  OCR ports: the sandbox implements the protocol in its own process, and so does the fake OCR in the development stack.
  The api never depends on a particular engine or model, so that another one can be plugged in by implementing a new
  worker.
- **The code written before these layers keeps its layout until it is restructured,** which is planned for the app, not
  yet for the OCR sandbox. Until then, a new file follows the layers, and a change to an older one adds no coupling that
  they forbid: no technology reached from code that holds a rule, no rule in an adapter, no framework type across a
  port. A file in a layer's directory, moved or new, imports none that is still outside the layers, which would bring it
  that file's couplings.

## Ports and wiring

- **Inner layers own their ports.** When the application needs the outside world, it declares an interface in its own
  vocabulary, and an adapter implements it. The application reaches a technology only through that port: the database,
  the library's files, the OCR sandbox, the HTTP API of the PC, the camera, the clock.
- **In the api, the application runs on Python's runtime without a port:** asyncio's event loop and what schedules the
  application's own code on it (its tasks, locks, events and sleeps, the loop's own time, which orders and never dates,
  and `to_thread` for a blocking port), since no data enters or leaves the program through them; `logging`, whose
  records no rule reads and whose handlers the composition root sets; and `secrets`, the secure random source, on which
  no rule depends. asyncio's servers, connections and subprocesses stay behind ports, like every other technology.
- **Only composition roots wire.** The entry points of each unit (the api's `scanmylib.__main__` and the application
  factory it calls, the app's `ScanMyLibApplication`, `AppContainer` and `MainActivity`, the web UI's `main.tsx`, the
  sandbox's `container_init`, `supervisor`, `worker` and `engine_environment`) and the tests choose and connect the
  concrete adapters, by hand: written by hand, the graph stays in one place and checked by the types, where a DI
  container would resolve it at run time, by tokens. No DI container, no service locator, no singleton, and no global
  or top-level mutable state shared between callers.
- **Plain data crosses boundaries:** values whose types belong to the inner side. No framework or platform type crosses
  a port: no FastAPI request, no `sqlite3.Row`, no Android `Uri` or `Context`.
- **A location crosses a port as a value that names its file and cannot open it,** so that an inner layer does no I/O
  that its types or its review would not show; only an adapter that reads or writes that file opens it.
- **A module's public API is its single entry point.** Everything else is internal, and nothing reaches inside another
  module. Inside a unit, a file is used only through what its language makes visible to the file that uses it, such as
  its exported names or the names its package shares within itself, never through a name kept to its own file or
  package, such as a Python name that starts with `_` or a Kotlin `private` one; a Kotlin `internal` name is visible to
  every file of the app. A directory adds no entry point of its own: no file, such as an `__init__.py` or an
  `index.ts`, re-exports the names of a directory's files.

## Responsibilities

- **The domain holds the rules and is pure:** no I/O, no clock, no global mutable state, no framework, no platform API.
  The rules of page numbering and of the reading order are the domain's.
- **The application orchestrates.** It passes the inputs to the domain, calls its ports and assembles the result. Any
  rule it needs belongs in the domain.
- **Adapters translate, nothing more.** An adapter converts between a technology and an inner layer, through a port or
  through the plain data the inner layer defines, and is named after that technology. It holds no business rule.
- **Composition roots decide no rule either.** They wire the adapters, and turn outside input into the requests of the
  inner layers.
- **OCR output is kept as the engine produces it.** No code compensates for the mistakes of a particular model, and raw
  LaTeX stays as it is: the display is fixed generically, as KaTeX renders formulas in the web UI.
- **Nothing is hard-deleted from the library:** a deleted document or page moves to `LIBRARY_DIR/.trash/`, and the
  folder that the store keeps for it, `LIBRARY_DIR/.store/<document id>/` or `LIBRARY_DIR/.store/<document id>/<page
  id>/`, moves into its trash folder with it, under `store/` and the same ids, with the scan and every reading it
  holds, or, where what stands at a deleted document's name is a symbolic link or a file, not a folder, or a folder
  that already holds a name `store`, into a trash folder of its own, `LIBRARY_DIR/.trash/<slug>-<time>-store/`, under
  the same `store/` and id, so that it never leaves the trash through a link. A name of a document's folder goes
  without the trash in two cases only:
  - **at any time, a hard link to a file that the store keeps for the same page,** read without following a link: the
    store still holds the file;
  - **at the start of the api only, a regular file of the same content as the stored file that replaces it,** under
    another inode, as a restore without hard links leaves it. The two are compared by size, then by SHA-256, both
    computed from the two files at that moment and never taken from a record, so that a stored file that changed
    leaves the copy, which may be the last good one, as it is. The copy is read without following a link, and one
    whose inode, size, modification time or change time differs before and after its hash stays as it is. This guard
    narrows the moment in which a file written at that name is replaced without the trash, and does not close it: what
    takes the name between the last look at the copy and the rename is replaced. That moment is accepted, since
    closing it would leave the page's name missing for a moment, where this replacement never leaves the name without
    a file. So no other code compares contents to remove a name: a publication sends such a copy to the trash.

  The api's own files in `LIBRARY_DIR/.database-copies/`, the folder of the database's copies, which holds no
  document, go without the trash in three cases only, each matched by its exact name at the folder's top level and
  never reached through a symbolic link, since the api wrote them and, while the database stays the one they copy,
  none holds what the copies it keeps do not:
  - **the unfinished copy at its aside name, `unfinished-copy.partial`,** which a stopped api left there, or which a
    copy that failed discards: it is no copy yet;
  - **a copy that a newer copy replaces under the same name,** when both are taken within the same second: the newer
    holds all the older held;
  - **the api's own older copies of the database,** named by the copies' exact pattern,
    `scanmylib-<YYYYMMDD>T<HHMMSS>Z.db`, which its retention removes after each copy it keeps, all but the copy just
    written and the newest copy of each of the seven days before its day: the copies it keeps still hold what an older
    copy of the same database held, up to the day. A database put back in place of a newer one, as a rollback of a
    deployment does, is no new database and sets nothing aside, so its first copy removes the newer one's other
    copies of that day.

  SQLite's own files never stand there, since the copy is built in the state directory, so the rule names none. A
  folder `earlier-<moment>/` there, into which a start on a new database moved the copies of an earlier one, is never
  removed, nor anything it holds, and neither is the folder `earlier-<moment>.pending/` that holds them until their
  moves are synced, which the api only renames `earlier-<moment>/` with what it holds: those copies may be all that
  remains of a database whose state directory was lost.
- **The output of the library is derived from the store, and never a source.** The output is what agents read: each
  document's folder, `INDEX.md` and `library.json`. The api writes its own files there from the database and from the
  store, `LIBRARY_DIR/.store/`, and puts back the ones that are missing; no code builds what it writes in the output
  from the output, so that a file changed, replaced or lost there never changes what the api publishes. The rule is
  about what the api writes there, not about every read: code that writes nothing in the output may read it, as the
  api does to serve a page's text, an export, a preview or `document.md`. A page's text in `document.md` is the
  Markdown that the store keeps of the page's current reading. Two kinds of page are the exceptions, since the store
  keeps nothing of either, so that its text is the Markdown of its document's folder: a page that is read and has no
  recorded reading, as a library written before the store holds until its output is adopted, and for as long as it
  cannot be; and a page that has a recorded reading and a key or an id that the store builds no path from, which the
  store cannot hold.
- **The api removes nothing that it did not write.** The output is no storage space, and nothing promises that a file
  or a folder that someone else put there stays, but no code removes or moves one: not to clean a document's folder,
  not to clean the library's root, since a cleanup would take files from a library in real use on a mistake about
  whose they are. Three cases only take one. Two move it to the trash: what stands at a name that a publication takes,
  and what a deletion takes with its document or its page, the document's folder, whole, or what stands at the page's
  names. The third replaces it without the trash, at the start of the api only: a regular file of the same content as
  the stored file that replaces it, under the guard that "Nothing is hard-deleted from the library" gives, since the
  store still holds that content.

## Stored and shared data

- **What is stored, sent, or crosses a thread or a process is plain data:** values in the types of the inner side that
  survive a round trip through their serialized form unchanged, with no handle, no closure, and nothing the
  serialization drops or alters. It then saves, travels and replays as it is. This covers the rows of the api's
  database, the files of the library (`document.json`, `library.json`, the Markdown), the JSON of the HTTP API, the
  messages of the sandbox protocol, and the app's database, upload queue and settings. Elsewhere, a type may hold
  behavior.

## SOLID

- **Single responsibility.** A function or a type has one reason to change, a file holds one concept, and a directory
  within a layer, such as the api's `adapters/sqlite/`, holds one concern, which for a directory of the adapters'
  directory is its technology. A function whose name needs an "and" does two things. When a change to one rule forces
  edits across unrelated concepts, the responsibilities are mixed.
- **Open for extension.** A new case is added as data, or beside the existing cases, without rewriting the code that
  handles them.
- **Substitutable implementations.** Every implementation of a port, the fakes of the tests included, and of the sandbox
  protocol, the fake OCR included, honors its whole contract: units, ordering, errors, missing values. The application
  behaves the same on a fake and on the real adapter.
- **Narrow ports.** A port offers only what its client uses, in the client's vocabulary, and nothing depends on methods
  it does not call.
- **Dependency inversion.** Policy depends on the abstractions it owns, the ports of the inner layers, never on a
  concrete technology.
- **No speculative generality:** no abstraction with a single caller and no rule behind it.

## Organization

- **Units, folders and files are named after domain concepts,** never after technical kinds: `utils`, `helpers`,
  `services`, `models` or `common`, nor their singulars.
