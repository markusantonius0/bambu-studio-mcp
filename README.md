# Bambu Studio MCP

Talk to your Bambu Lab printer through the AI app you already use. Ask for a model, have it sliced, look at the preview, say yes, and it prints. Ask how it's going, and your AI looks through the printer's camera.

It works on your own Windows PC, through Bambu Studio and your normal Bambu sign-in. It isn't made by or connected to Bambu Lab.

![The setup pages](docs/setup.png)

## What you need

- A Windows 10 or 11 PC that is on and signed in while you print
- [Bambu Studio](https://bambulab.com/en/download/studio), in English, signed in to your Bambu account
- Any Bambu Lab printer that Bambu Studio lists
- An AI app that can use MCP servers: Claude, Claude Code, Codex, Gemini CLI, Cursor, VS Code, LM Studio or another. Some need a paid plan or an API key

## Install

1. Download `BambuStudioMCP-Setup.exe` from the [latest release](https://github.com/markusantonius0/bambu-studio-mcp/releases/latest) and open it.
2. Windows will probably say "Windows protected your PC", because the installer isn't signed. Choose **More info**, then **Run anyway**. If Smart App Control is switched on, Windows may block it completely. The only way past that is switching Smart App Control off, and that is up to you.
3. Tick **Include the phone website** if you want it. You can also add it later by running the installer again.
4. Setup opens in your browser when it's done.

You don't need an administrator password. Everything else is included.

## Set up and calibrate

Setup has seven steps. You can stop after any of them and carry on later from the Start menu: **Setup and calibration**.

1. **Bambu Studio** is found and in English.
2. **Your printer:** model, nozzle size, usual plate.
3. **Printer check:** reads the printer, takes a picture, and opens the send window without sending. You confirm that the temperatures match the printer's screen. Whatever hasn't been checked stays off.
4. **Calibration:** the printer's own calibration, photos of the bed with and without the plate, and the camera. The camera part prints a very thin sheet with nine marks, then you click them in a photo.
5. **Your AI app:** setup adds the printer to it and keeps a copy of the settings file it changes.
6. **Extras:** all off until you switch them on.
7. **Finish.**

![Clicking the marks in the camera photo](docs/calibration.png)

## What it does before a print

- Your AI shows you the time, the filament and a preview, and asks for your yes to that exact file. A changed file needs a new yes.
- It checks with the camera that the plate is on and empty. That counts for one print and 15 minutes. If your AI can't see pictures, you look and tick a box on the PC.
- It never cancels a print unless you ask for that.

Keep your AI app's own question before it uses a tool switched on for sending, stopping and heating.

## The phone website (optional)

See the printer, queue prints and chat with an AI from your phone, in your home. Choose a password under **Extras** in setup, start it, and allow phones on your Wi-Fi.

- The chat works with Claude, OpenAI, Gemini, Ollama, LM Studio, or another service that speaks OpenAI's format. Online ones need an API key and bill you for use. A Claude or ChatGPT subscription doesn't cover that.
- A print from the chat starts only when you tap **Start print** under a fresh photo of the plate.
- Don't open the website to the internet. It's made for your home network.

![The website on a phone](docs/website.png)

## Extras

| Extra | What it does |
|---|---|
| Smart plug | Your AI can switch the printer on and off through Home Assistant, never during a print |
| MakerWorld collection | Adds finished MakerWorld prints to a collection of yours |
| Auto-eject (A1) | Pushes the finished part off the front. **It has never been run on a real printer.** Try "dry run" first and stay with it |
| Bed guard (A1) | Fixes the "Heatbed temperature malfunction" some A1 printers have. It acts by itself, and can cancel and restart a print that is stuck before its first layer |
| Privacy screen | A black screen for a PC that stays signed in for the printer |

## Good to know

- **This package has not been tried on a real printer yet.** The program it was made from is used with an A1. For the other models, only slicing and calibration were tested, without a printer. That is what the printer check is for. If something doesn't work on yours, it stays off and tells you why.
- Not every AI app and online service could be tried either.
- It opens a second Bambu Studio window and keeps it behind your others. Leave it open.
- A Bambu Studio update can change things. If something stops working, run **Printer check** again from the Start menu.
- One printer, one PC.

## Your data

Settings, sliced files and photos are in `Bambu Studio MCP` in your user folder, for example `C:\Users\you\Bambu Studio MCP`. Nothing is sent anywhere by this program itself, except to MakerWorld when you search it. What your AI reads, camera pictures included, goes to the AI you chose. Keys and tokens are encrypted for your Windows account.

To remove it, use **Uninstall** in the Start menu. It takes back what it added to your AI apps, and asks before deleting your settings and print history.

## From the source

```powershell
uv sync
uv run python tools/test.py
cd website; npm ci; npm test
uv run python packaging/build.py
```

The last one needs Inno Setup 6 and Node.js, and makes `dist/BambuStudioMCP-Setup.exe`.

Licences of everything included are in `packaging/licenses` and, once installed, in the `licenses` folder.
