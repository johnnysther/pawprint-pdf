# Pawprint PDF

**English** | [한국어](README.ko.md) | [日本語](README.ja.md)

A free PDF editor for Windows. Click a line to edit the text, or drag an image to move it. Convert to Word and Excel, merge and split files, run OCR, redact, and sign.

- Free for personal and commercial use
- No page limits, no watermarks, no locked features
- No account, no ads, and your files never leave your PC

![Editing a line of text in Pawprint PDF](docs/images/edit.en.png)

I live in Korea, and I couldn't find a good free PDF editor here, let alone one that could deal with Korean paperwork. So I made one for myself and people I know. It turned into a decent general-purpose editor, so here it is.

The app comes in English, Korean, Japanese and Simplified Chinese. It uses your Windows display language by default, and you can change it under **Settings > 언어 (Language)**.

## Download

| | |
|---|---|
| [**PawprintPDF_setup.exe**](../../releases/latest/download/PawprintPDF_setup.exe) | Installer, 64 MB |
| [**PawprintPDF_portable.zip**](../../releases/latest/download/PawprintPDF_portable.zip) | Portable, 88 MB. Unzip and run `요랑이PDF.exe` |

Needs 64-bit Windows 10 (1809 or later) or Windows 11. I've only tested it on Windows 11 so far.

I haven't paid for a code signing certificate, so SmartScreen will probably warn you the first time. Click **More info**, then **Run anyway**. If you'd rather check first, the SHA-256 hashes are on the [release page](../../releases/latest), or you can [build it yourself](#running-from-source).

The app has no networking code at all: no telemetry, no update checks. Links open in your browser, and only when you click them. When you close the window, it really quits.

## Editing

### Text

Click a line and type. You can change the font, size and color while you're there, or find and replace across the whole document. Use Copy Formatting to copy the style from one bit of text to another.

### Images

Images that are already in the PDF work the same way. Click one to drag it to a new spot, resize or rotate it, swap it out, delete it, or save it to a file. Pawprint compares the page before and after the edit. If anything else on the page would change, it cancels the edit and lets you know.

### Tables

Right-click a table and choose **Edit Table** to insert or delete rows, columns and cells. A new row gets the same borders, shading and font as the row next to it, and the content below moves down to make room. If the change could damage the page, Pawprint leaves the page alone and tells you why.

### Markup, forms and signatures

Add text, images, shapes, check marks, highlights, underlines, strikethroughs, notes and pen strokes. Fill in forms. Draw your signature with a mouse or a pen. To erase a highlight, drag over it in the opposite direction. Undo works on all of it, and your original file is never overwritten.

## Converting and organizing

Export PDFs to Word, PowerPoint, HWPX, plain text or images, and export tables to Excel. Going the other way, you can make PDFs from Word, Excel, PowerPoint, HWP and image files. You can also compress PDFs and protect them with a password.

Merge files, or split them by page count or file size. Drag pages to reorder them. You can also rotate, duplicate, crop, delete or replace them. You can add page numbers, headers, footers, watermarks and covers, too.

![Start screen](docs/images/home.en.png)

## Redaction

Whatever you cover is deleted from the saved file, not hidden under a black box. Redact by hand, redact every search result at once, or let Pawprint look for card numbers and email addresses. When the app is set to Korean, it also finds Korean ID, passport, phone and account numbers and street addresses.

I test this more than anything else. I make two documents that differ only in the words I'm going to redact, redact both, and compare every object in the saved files. If even one byte gives away which original a file came from, the test fails.

It can't find names on its own, so read through the document before you send it.

## Scans

OCR lets you search, copy and even edit the text on scanned pages. It uses the engine built into Windows, so nothing gets uploaded. You can also straighten pages, clean up yellowing and shadows, and remove blank pages in one go.

## Reading

- Tabs, two-page view, and dark mode with an option to darken the pages too
- Full-screen presentation mode with a laser pointer
- Snip any part of a page and paste it as an image or text
- Compare the text of two PDFs, or search a whole folder
- Measure lengths and areas on drawings, in feet and inches or metric units
- Print several pages per sheet, print as a booklet, or leave out notes and highlights

## Seals

Got a photo of your company seal? Pawprint removes the paper background and places the seal in the PDF at actual size. If you don't have a seal, you can make one in the app.

![Making a company seal](docs/images/seal.en.png)

## Speed

I care about this a lot, so I timed it against Edge on the same PC, from launch until the first page finished rendering:

| Document | Pawprint PDF 5.0 | Microsoft Edge 159 |
|---|---:|---:|
| 79 pages, 1.7 MB | **0.55 s** | 0.68 s |
| 569 pages, 14 MB | **0.61 s** | 0.78 s |
| 220 pages, 1 GB | **0.70 s** | 2.13 s |

With the 569-page file open, Pawprint used 257 MB of memory and Edge used 393 MB. Edge is a whole browser, so that isn't entirely fair to it.

<details>
<summary>How I measured</summary>

- December 30, 2026. Windows 11, AMD Ryzen 5 7500F, 32 GB RAM.
- The app was closed before each run. One warm-up run each, then I alternated between them and took the median of 5.
- Edge had a fresh profile with no extensions. I read memory use 7 seconds after opening the file, child processes included.
- Your numbers will be different.

</details>

## For Korean paperwork

Set the language to Korean and you also get:

- **156 templates** for offices, courts, schools, churches and home, each with a filled-in example. You can drag things around on the page to reposition them. There are employment contracts, pay slips, quotes that calculate their own totals, nameplates, binder labels and more.
- **ID card copies.** Take a photo of an ID card, and Pawprint straightens it and places it on an A4 page at actual size. It also covers the second half of the resident registration number.
- **Your own forms.** Import a form your company uses, in HWP, Word, Excel or PDF, and Pawprint turns the blanks into fillable fields.
- **Bulk PDFs from Excel.** Put one person per row and get one PDF for each.
- **Ganin**, a seal stamped across the edges of a contract's pages, and a **scanned look** for the offices that still ask you to print, stamp and scan.

Contracts and consent forms are a starting point, not legal advice.

![Filling out an employment history certificate](docs/images/new.png)

## Good to know

- You need Hancom Office to open HWP files, and Microsoft Office to open Word, Excel or PowerPoint files. You don't need either one to export.
- Unsaved work can be recovered after a crash.
- Version 5.1 passes 10,657 of 10,658 automated tests. The one that fails is OCR misreading a small digit in a blurry scan. I also run it against about 1,200 troublesome PDFs, most of them from other PDF projects' bug reports. Badly damaged files can still be slow or fail to open.

## Running from source

You'll need Windows and Python 3.14.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python yorang.py
```

To build a standalone app into `dist/`:

```powershell
.venv\Scripts\python -m PyInstaller --noconfirm yorang.spec
```

Built with Python, [PySide6](https://doc.qt.io/qtforpython-6/) and [PyMuPDF](https://github.com/pymupdf/PyMuPDF). The UI font is [Pretendard](https://github.com/orioncactus/pretendard).

## Bugs and feature requests

[Open an issue](../../issues). For bugs, include your Windows version and what you did right before it happened. Issues are public, so please don't attach anything with personal info in it.

This is a one-person project, so I can't always reply right away.

## License

[AGPL-3.0](LICENSE). Fork it, change it, ship it. Just publish your source under the same license and mark it as modified. The 요랑이 PDF name and logo aren't covered, so use your own. [Details](docs/licenses/요랑이PDF_이름과%20로고.txt) (Korean).
