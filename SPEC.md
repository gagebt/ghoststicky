# GhostSticky Specification (User Requirements)

This document captures the full user specification for this project.

## 1) Product Goal

Create a sticky-note-like desktop utility for Windows that is fast to use, visually minimal, and persistent across restarts/reboots.

## 2) Windowing And Desktop Behavior

R1. The app must present notes as frameless utility windows (sticky-note style).

R2. Note windows must not occupy normal taskbar app slots.

R2a. The app must provide a separate notification-area icon, normally available from the taskbar overflow/hidden-icons drawer.

R2b. Primary-clicking the notification-area icon must show the notes. Right-clicking it must provide Show notes, New note, Bin, and Exit commands. Exit must save the current notes successfully before the process quits.

R2c. The Bin command must open one reusable, scrollable window that lists all closed notes newest-first. It must open a selected note in one temporary, read-only note view that closes after settled focus moves outside it, without changing the archived record. Restore must remain a separate explicit action.

R3. Notes must not be minimizable.

R4. Notes must support all-virtual-desktop behavior.

R5. Notes must support both over-all-windows and under-all-windows modes, toggleable per note.

R6. New notes should be easy/fast to create.

## 3) Focus, Header, And UI Visibility

R7. UI details must hide when unused.

R8. When a note loses focus, its title/header controls must collapse.

R9. Expanding/collapsing header controls must not shrink the main text area; window height should change instead.

R10. Non-collapsed notes must show no header text.

R11. Notes must support a full collapsed mode where only header is visible.

R12. Collapsed notes must show only the first line of note content in the header, ellipsized when needed.

R13. Collapse must be triggered via a button press.

R14. Expanding from collapsed mode must be triggered by header press/click.

R14a. Header-click expansion should reopen read-only first and must not immediately move focus into the raw editor; explicit body/edit interaction should enter edit mode while that note remains active.

R14b. Clicking an already expanded inactive note should activate it and enter edit mode instead of collapsing it.

## 4) Editing And Formatting

R15. Notes must support per-note color themes.

R16. Formatting controls must exist in the header bar.

R17. Formatting controls include at least bold, italic, and underline.

R17a. Clipboard paste should support rich HTML formatting fragments plus common link/image/file sources; pasted local files and clipboard bitmaps should be stored as local app attachments and inserted as Markdown links/images using the saved local filenames.

R17b. Dragging local files onto a note should insert Markdown links/images through the same attachment pipeline as file paste. Clicking rendered preview links should open their URL/protocol or local file target instead of entering raw edit mode.

R17c. Edit mode should keep the raw note text authoritative while using safe, non-persistent display decoration for inline emoji where supported.

## 5) Layout/Resizing/Dragging

R18. Open notes must be resizable from hidden side and corner zones without visible grips.

R19. Collapsed notes must remain draggable.

R20. Collapsed notes should be width-resizable.

## 6) Note Creation Defaults

R21. New notes must inherit defaults from the previous/active note.

R22. Inherited defaults include visual/behavioral state such as size, color/theme, and layer mode, but not collapsed/minimized state; newly created notes should open expanded for editing unless a persisted/imported payload explicitly says otherwise.

## 7) Persistence And Recovery

R23. Notes must autosave without requiring manual action.

R24. Notes must autoload on startup.

R25. Persistence must survive reboot/crash scenarios.

R25a. The app must create a dated daily backup from recoverable note payloads and must not let a low-confidence fallback replace a better daily backup.

R25b. If the primary state file is missing or low-confidence, startup should recover from the best recoverable candidate across the rolling backup and dated daily backups before accepting a low-confidence fallback note set.

R26. Closing any note, including the last open note, must move its record to the recoverable Bin instead of deleting it.

R27. Closed notes must remain stored but be ignored (not reopened) on startup.

R27a. Closing the last open note must leave the process and notification-area icon running so the Bin remains available.

## 8) Stability Requirements

R28. After losing focus, notes must remain stable and writable when refocused.

R29. Header button clicks must not cause immediate focus thrash/loss that prevents writing.

## 9) Acceptance Summary

A build is accepted when R1-R29 are satisfied with no regressions in core behavior:
- Create/edit/format notes
- Collapse/expand behavior
- Drag/resize behavior
- Persistence/reload behavior
- Layer/window behavior
- Notification-area New note, closed-note Bin, and save-before-Exit behavior
