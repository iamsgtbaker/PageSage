# Installing Page Sage on a Mac

Page Sage runs on your own Mac and opens in your web browser. You only need to do steps 1 to 4 once.

## 1. Check for Python

Open **Terminal** (press `Cmd+Space`, type "Terminal", press Return) and run:

```bash
python3 --version
```

- **Python 3.11 or higher** (such as 3.11.4 or 3.14.0): you're ready, so go to step 2.
- **A lower version, "command not found", or a pop-up about developer tools:** close any pop-up without installing. Download Python from [python.org/downloads](https://www.python.org/downloads/) and run the installer. Then open a **new** Terminal window and check the version again.

Installing a newer Python won't remove the one you have.

## 2. Download Page Sage

1. Go to the [latest release](https://github.com/iamsgtbaker/PageSage/releases/latest).
2. Under **Assets**, click **Source code (zip)**.
3. If it doesn't unzip by itself, double-click the file in Downloads.
4. Move the `PageSage` folder (its name includes the version number) to where you want to keep it, such as Documents. **Your indexes are saved inside this folder, so don't delete it.**

## 3. Go to the folder in Terminal

Type `cd` followed by a space, drag the Page Sage folder from Finder onto the Terminal window, and press Return.

## 4. Install

Run these one at a time, waiting for each to finish:

```bash
python3 -m venv .venv
```

```bash
.venv/bin/python -m pip install -r requirements.txt
```

This keeps Page Sage's packages in its own folder, so it won't affect anything else that uses Python.

## 5. Start Page Sage

```bash
.venv/bin/python web_app.py
```

Open **http://127.0.0.1:5757** in your browser. Create your first index, or load the demo to look around.

- Ignore the "development server" warning. It's normal.
- Keep the Terminal window open while you use Page Sage.
- To stop, press `Ctrl+C` in Terminal.

## Next time

Repeat steps 3 and 5.

## If something goes wrong

- **"No such file or directory":** Terminal isn't in the Page Sage folder. Repeat step 3.
- **"Address already in use":** Page Sage may already be running in another window. If it isn't, start it on another port with the command below, then open http://127.0.0.1:8123.

  ```bash
  PAGESAGE_PORT=8123 .venv/bin/python web_app.py
  ```

- **Anything else:** [report it on GitHub](https://github.com/iamsgtbaker/PageSage/issues) and include the message you see.

---

[Back to the README](README.md)
