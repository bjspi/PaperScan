# Architecture

PaperScan turns phone photos of documents into searchable, well-named PDFs. It has two
front ends — a PySide6 desktop app and a rich-click CLI — on top of one Qt-free core.

## Layers

```mermaid
flowchart TB
  subgraph Presentation
    GUI["gui/ — windows, panels, dialogs, background tasks, theme"]
    CLI["cli/ — rich-click commands, console output"]
  end
  subgraph Application
    PIPE["pipeline.py — two-phase export workflow"]
    SES["session.py — pages being edited, split into documents"]
    CMP["comparison.py — render and rate filter variants"]
    SET["settings.py — persisted, typed settings"]
  end
  subgraph Domain
    IMG["imaging/ — geometry, border detection, filters, variants, model import"]
    OCR["ocr/ — Tesseract lines with positions"]
    EXP["export/ — jpegli, PDF with text layer, file names"]
    AI["analysis/ — vision backends, document analysis, variant rating"]
    CAP["capture/ — photo files, ADB import"]
  end
  subgraph Platform
    PT["platform_tools.py — find and run external tools"]
    TS["tool_setup.py — install tools"]
    AP["app_paths.py — per-user directories"]
    LG["app_logging.py — rotating log file"]
    WK["workers.py — small thread pool for pages"]
  end
  GUI --> SES & PIPE & CMP & SET & CAP & TS
  CLI --> PIPE & CMP & SET & CAP & TS
  SES --> PIPE
  CMP --> PIPE & IMG & AI
  PIPE --> IMG & OCR & EXP & AI & CAP
  OCR & EXP & AI & CAP --> PT
  TS & SET --> PT
  SET & PT & TS & LG & IMG --> AP
  SES & PIPE & CMP --> WK
```

| Layer | Rules |
| --- | --- |
| Presentation | The only layer with Qt or console output. No image maths, no file formats. Slow work runs as background tasks. |
| Application | Orchestrates domain modules; owns progress, cancellation and the two export phases. Qt-free and unit-tested. |
| Domain | Pure functions and frozen dataclasses grouped by business domain. No Qt, no settings file access. |
| Platform | Everything OS-specific: tool lookup (incl. Homebrew and vendor install folders), subprocesses without console windows, downloads, paths, logging, the page thread pool. |

Optional dependencies (`ai-edge-litert`, `openai`, `pillow-heif`) are imported once at module
level and degrade gracefully when missing; there are no function-local imports. `openai` is a
lazy module (`importlib.util.LazyLoader`): it runs on the first request, not at every start.

## Modules

### Domain

| Module | Responsibility |
| --- | --- |
| `imaging/geometry.py` | `Quad`, `Point`, `Rotation`; corner ordering, IoU, perspective warp, rotation, long-edge limit. |
| `imaging/border_detection.py` | Optional TFLite corner model + OpenCV contour search, combined by agreement. |
| `imaging/filters.py` | `FilterSettings`, `FilterMode`; background-normalising document filters, photo levels, black & white. |
| `imaging/filter_variants.py` | Presets, one-parameter sweeps, `field=value` text conversion, overview sheet. |
| `imaging/model_import.py` | Installs an optional `.tflite` page corner model. |
| `capture/photo_files.py` | Loading with EXIF orientation (and HEIC), capture time, folder listing, EXIF thumbnails. |
| `capture/adb_import.py` | `AdbClient`: chooses the phone (serial, else USB, else Wireless debugging via a configured address or mDNS), pairs over Wi-Fi, lists, reads header bytes, thumbnails, pulls and deletes phone photos. |
| `ocr/recognition.py` | Tesseract TSV → `OcrLine`/`OcrPage`; fails loudly if no TSV comes back; `missing_languages`. |
| `export/jpeg_encoding.py` | cjpegli (jpegli) with a Pillow fallback; never writes metadata. |
| `export/pdf_builder.py` | One JPEG per page plus invisible text stretched to each line box. |
| `export/naming.py` | `FileDateStyle`, `<date> Title.pdf`, cleaning of typed names, unique paths. |
| `analysis/vision.py` | `ask_vision_json` for OpenAI, Claude Code CLI and Codex CLI; `available_providers`. |
| `analysis/document_analysis.py` | Prompt and parsing for title, date, summary, keywords, OCR line corrections. |
| `analysis/variant_rating.py` | Prompt and validation for choosing the best filter variant. |

### Application

| Module | Responsibility |
| --- | --- |
| `pipeline.py` | `open_page`, `flatten_page`, `render_page`; `prepare_export` → `ExportDraft` → `write_export`; `prepare_documents` runs several documents with one progress; `reanalyse` for AI on demand; `choice_for` builds names. |
| `session.py` | `DocumentSession` handles page order, document boundaries, shared and individual filters, outline adjustments, rotation, phone origins and undo (snapshots of the immutable pages). `load_session_pages` loads several photos at a time. A small full-photo cache serves the loupe and preview. |
| `comparison.py` | Flattens a page once, renders all variants, rates them, writes files and the overview. |
| `settings.py` | `AppSettings` and sections, `ColorTheme`; JSON store; `normalized`, dotted get/set. |

### Presentation (GUI)

| Module | Responsibility |
| --- | --- |
| `gui/app.py` | Starts Qt (Fusion style, app icon, Windows taskbar identity, splash screen). |
| `gui/main_window.py` | Composition root of the GUI: wires panels to the session and runs background jobs. |
| `gui/page_strip.py` | Thumbnail column with document headers; Shift/Ctrl selects several pages for rotation and filter changes; drag to reorder; right-click menu. |
| `gui/page_toolbar.py` | `PageAction`s for the current page (rotation: all selected pages): icon bar above the editor, shortcuts, context menu. |
| `gui/corner_editor.py` | Draggable corners and edges on the photo (view turned like the page), magnifier fed by the full-resolution photo. |
| `gui/filter_panel.py` | Presets, mode buttons, gray switch, fine-tuning sliders, page scope. |
| `gui/output_panel.py` | Longest page edge and JPEG quality, saved immediately. |
| `gui/workflow_panel.py` | OCR and AI status, page count, export button and progress for preparation and saving. |
| `gui/export_dialog.py` | Review dialog for one or several documents (list plus one `DocumentForm` each): AI on demand, title, date, editable file name; shared folder, open after saving, phone deletion. |
| `gui/compare_dialog.py` | Variant grid that opens at once and fills in when rendering finishes. |
| `gui/phone_dialog.py` | Phone photo grid with lazily loaded EXIF thumbnails and series preselection. |
| `gui/phone_connection.py` | Connection check and Wi-Fi pairing on the phone settings page; search dialog that retries until a phone appears. |
| `gui/settings_window.py` | Sidebar settings declared as data (`SettingsPage` → `SettingsSection` → `SettingField`). |
| `gui/setup_panel.py` | Tool status badges and one-click installation. |
| `gui/setting_rows.py`, `toggle_switch.py`, `number_field.py`, `scroll_safe.py`, `window_size.py`, `line_icons.py`, `image_view.py`, `images.py` | Reusable widgets and helpers. |
| `gui/theme.py` | Light/dark palettes and the style sheet. |
| `gui/tasks.py` | Thread-pool tasks that report back through signals. |

### Presentation (CLI)

`cli/main.py` defines the commands (`scan`, `compare`, `phone`, `setup`, `doctor`, `model`,
`config`; no command opens the GUI) and `cli/output.py` the banner, themes, tables and JSON output.

## Data flow

1. **Capture** — `AdbClient` lists phone photos, reads their EXIF thumbnails for the picker and
   pulls the chosen ones; local files and folders go straight in.
2. **Open** — `open_page` detects the outline: model (if imported) → precise contour when both
   agree → model alone → contour alone → whole photo.
3. **Edit** (GUI) — detection and the 1400 px working copy share one photo decode. The editor
   and thumbnails use the copy. The preview uses the original at output size before JPEG encoding.
   At 100% each output pixel occupies one physical display pixel, including on scaled displays.
4. **Prepare** — `prepare_export`: warp → rotate → limit edge → filter → jpegli → Tesseract lines;
   the pages of all documents share one pool of up to four threads, each Tesseract run uses one
   thread. Then one AI request per document if a provider is configured. If it fails, the draft
   carries the reason: the GUI still offers the pages for saving, the CLI stops with the error.
5. **Review** — title, date, file name, summary; *Ask AI* re-runs the analysis on the prepared
   draft with any available provider.
6. **Write** — `write_export` embeds the JPEGs and the text layer under the chosen file name;
   folder, *open after saving* and the filter are remembered; phone photos are deleted on request.
   A cancelled or failed save keeps the drafts and entered names for the next attempt.

## Threading (GUI)

* Slow work runs on Qt's thread pool through `gui.tasks.start_task`; results arrive by signal on
  the main thread. Tasks receive frozen dataclass snapshots, never widgets.
* Running tasks stay referenced until their result is delivered; results arriving while the app
  shuts down are dropped and logged.
* Each edit invalidates pending preview results immediately. One full render runs at a time.
  After the debounce only the latest request runs and only changed thumbnail rows refresh.
* Loading, phone import and export can be cancelled: a `threading.Event` checked between steps.
  Waiting pages are dropped; a page in work finishes in the background and is discarded.

## Settings

* One JSON file, `~/.PaperScan/config.json`, shared by GUI and CLI; written atomically;
  unreadable files are renamed aside; unknown keys and wrong types fall back to defaults.
* Every value has its declared type (enums included). `normalized` re-applies the loader's type
  conversion to settings coming from widgets, because Qt returns enum members as plain strings.
* The settings window, the output panel and the save dialog edit the same values and keep each
  other in sync without overwriting unsaved edits elsewhere.
* Qt saves the main window geometry separately in `~/.PaperScan/window.ini` after close
  confirmation. Qt restores the maximized state and adjusts for changes in available screens.

## Logging

`app_logging.setup_logging` (called once by the CLI entry point, which also starts the GUI)
writes INFO and above to `~/.PaperScan/logs/PaperScan.log`, rotated at midnight and
kept for 14 days. It records each workflow step — phone listing, copying and deleting, page
detection, per-page size and OCR line count, AI provider and response time, written PDF, saved
settings — and every failure with its traceback. The GUI shows failures in the status bar and
points to the log file.

## Design decisions

* **Background estimation per block.** The paper colour is the per-channel
  histogram mode of ~40 px blocks; non-paper blocks are filled from their nearest paper
  neighbours. Chessboard distance identifies the nearest ring and integral images provide
  the mean colour on that ring. A blurred, scaled block map gives the local background.
  Tone mapping uses two 256×256 lookup tables and runs in strips to bound temporary arrays.
* **OCR positions from Tesseract, text optionally from a vision model.** The model corrects
  numbered lines; boxes never move.
* **Tesseract TSV requested via `-c tessedit_create_tsv=1`**, because downloaded tessdata folders
  lack the `tsv` config file; output without a TSV header is an error, never an empty text layer.
* **No binaries or models in Git.** An optional model is imported at runtime; tools are
  installed by `tool_setup` into folders marked with `.nobackup`; local scratch material lives in
  the git-ignored `local_research/`.
* **Fusion style.** The native Windows 11 style paints combo box popups itself (black in light
  mode); Fusion draws everything through the style sheet on every platform.

## Testing

* `tests/test_imaging.py` — geometry, contour detection, filters on synthetic photos.
* `tests/test_documents.py` — OCR parsing and the TSV guard, AI answer parsing, file names and
  date styles, PDF text layer positions, settings persistence and backup markers.
* `tests/test_variants.py` — presets, sweeps, text conversion round trip and rating.
* `tests/test_multiple_documents.py` — split, join, moves across documents, split at pauses,
  crop steps, deletion eligibility and save dialog choices.
* `tests/test_workflow.py` — batch PDF output, name collisions, progress, cancellation and filter scope.
* `tests/test_main_window.py` — drag and drop, broken photos, page filters, undo, page moves,
  typed numbers, and drafts that survive a cancelled or failed save.
* `tests/test_phone_connection.py` — phone choice: USB before Wi-Fi, mDNS fallback, configured
  address, several phones, pairing replies and incomplete transfers (adb is faked).
* `tests/test_gui_settings.py` — typed settings, zoom and panning across image updates.
* `tests/test_tool_setup.py` — recovery from an interrupted language download.

No test needs Tesseract, adb, a model, network or personal data.

## Continuous integration and releases

* `.github/workflows/ci.yml` — ruff, mypy and pytest (Windows, macOS, Linux) on every push to
  `main` and on pull requests.
* `.github/workflows/release.yml` — on an annotated tag `vX.Y.Z`: runs the same CI without macOS, checks that the
  tag matches `paperscan.__version__`, builds wheel and sdist and publishes a GitHub release whose
  notes come directly from the annotated tag plus a link comparing it to the previous release.
  Use `git tag -a vX.Y.Z --cleanup=verbatim -F notes.md` to preserve Markdown headings.
  The version lives only in `src/paperscan/__init__.py`.
