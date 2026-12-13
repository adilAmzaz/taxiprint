# TaxiPrint

Desktop app for a taxiphone / print shop. It receives PDF and JPEG/PNG files from
**Gmail** and **WhatsApp**, removes blank pages, computes the price and
prints them automatically or after one click.

- Price: **0.50 € first page + 0.20 € per extra page** (blank pages are not counted).
- Works on **Windows and Linux** (Python 3.10+).

## 1. Install

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux: source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The first run creates `config.json`. By default only the **watch folder** is on:
drop a PDF in `data/drop_here/` to test without Gmail or WhatsApp.

### Printer
- **Windows**: install [SumatraPDF](https://www.sumatrapdfreader.org) (free). It prints
  silently with no window. Without it, the app uses the default PDF reader, which is less reliable.
- **Linux**: CUPS (`sudo apt install cups-client`). Check with `lpstat -a`.

## 2. Gmail (official API)

1. Go to https://console.cloud.google.com, create a project, and enable **Gmail API**.
2. Set up the **OAuth consent screen** (External) and add the shop's address as a test user.
3. Go to **Credentials**, choose **Create OAuth client ID** > **Desktop app**, download the JSON and
   save it as `credentials.json` next to `main.py`.
4. In `config.json`: `"gmail": {"enabled": true, "poll_seconds": 20}`.
5. Start the app. The browser opens once to authorize, then the app saves `token.json`.

Handled emails are marked as read and labelled `TaxiPrint/Done`, so they never print twice.

## 3. WhatsApp (official Business Cloud API)

WhatsApp Desktop has **no API**. The official way is the WhatsApp Business Cloud API:

1. Go to https://developers.facebook.com, create a **Business** app and add the **WhatsApp** product.
2. Register the shop number. A number used with the Cloud API can no longer be used in the
   normal WhatsApp app, so use a dedicated SIM.
3. Create a **permanent access token** (Business Manager > System users).
4. Make the webhook reachable from the internet, for example with Cloudflare Tunnel (free):
   `cloudflared tunnel --url http://localhost:8080`
5. In Meta: set the webhook URL to `https://<your-tunnel>/webhook` with the same verify token as in
   config, then subscribe to **messages**.
6. In `config.json`:
   ```json
   "whatsapp": {"enabled": true, "port": 8080, "access_token": "EAAG...",
                "verify_token": "my-secret-word", "app_secret": "..."}
   ```

Receiving messages is free. Meta only charges for conversations the business starts.

## 4. Use

- **Orders**: files from the same client (same source and sender) arriving less than
  `group_minutes` (default 5) apart are grouped into one order, shown as one row. An order is
  priced as one job (0.50 € for its first page, 0.20 € for each other page) and printed in one
  go, as a single merged PDF.
- **Viewer**: select an order to scroll through all its files and pages. **Remove** takes a file
  out of the order (price updated at once); **Restore** puts it back.
- **AUTOMATIC PRINTING: ON**: an order prints `auto_print_delay` seconds (default 15) after its
  last file arrived, so all the client's files come out together.
- **OFF**: click **PRINT ORDER** or **Reject order**. Turning automatic mode on prints every
  order still waiting.
- **Print options** (panel under the viewer, per order): copies, color or black & white, paper
  (A4, A3, A5, Letter, Legal), one/two-sided, orientation, scale, and a page range such as
  `1-3, 5` (pages left out are shown faded). The price follows: copies multiply the pages, and
  black & white / color each have their own rate in `config.json` → `"prices"`.
  The viewer shows the pages **exactly as they will be printed**: the app builds the final PDF
  itself (paper size, orientation, scale, grayscale for black & white, see `core/layout.py`)
  and sends that same file to the printer. You never need to open SumatraPDF: the app runs it
  in the background, without a window, only to send the file to the printer.
  **Save as default** applies the current options to every new order (`"print_defaults"`).
  On Windows the options need **SumatraPDF** (free). It is not a pip package; download the
  portable version into the project (no Windows install) with `python tools/get_sumatra.py`.
  It lands in `tools/SumatraPDF/SumatraPDF.exe`, which the app checks first. When building the
  .exe, copy the `tools/SumatraPDF` folder next to `TaxiPrint.exe`.
- **Checkboxes**: *Receive from* Gmail / WhatsApp and *File types* PDF / Images turn sources and
  file types on or off immediately; the choice is saved in `config.json`.

## 5. Build a .exe (Windows) or binary (Linux)

```bash
pyinstaller --noconsole --onefile --name TaxiPrint main.py
```
Put `config.json` and `credentials.json` next to the generated executable.

## Tests
```bash
pytest -q
```
