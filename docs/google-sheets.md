# Google Sheets setup

The app can copy every expense into one Google Sheet automatically, with a live total at the bottom.
It's free and needs no credit card. The setup takes about 10 minutes and is done once.

The app signs in to Google with its own robot account, called a *service account*. You create that
account, download its key, and share your sheet with it.

## 1. Create the Google key

1. Open <https://console.cloud.google.com/> and sign in with your Google account.
2. At the top, click the project picker, then **New project**. Name it `Household Expenses` and click
   **Create**. Make sure the new project is selected afterwards.
3. Open <https://console.cloud.google.com/apis/library/sheets.googleapis.com> and click **Enable**.
4. Open <https://console.cloud.google.com/iam-admin/serviceaccounts> and click **Create service account**.
   - Name: `household-sheets`
   - Click **Create and continue**, skip the optional role step, then click **Done**.
5. Click the new service account, open the **Keys** tab, then **Add key → Create new key → JSON → Create**.
   A file such as `household-expenses-1a2b3c.json` downloads.
6. Rename that file to **`google-service-account.json`**.

Treat this file like a password. Never e-mail it, and never put it in the project folder or on GitHub.
The project's `.gitignore` ignores files with this name, as a safety net.

## 2. Give the key to the app

### On your PC (`uv run household`)

1. Move the file to a private folder **outside** the project, for example
   `C:\Users\<you>\secrets\google-service-account.json`.
2. Add this line to `.env` (forward slashes work on Windows):

   ```env
   GOOGLE_SERVICE_ACCOUNT_FILE=C:/Users/<you>/secrets/google-service-account.json
   ```

3. Restart the app.

### On Render (the live site)

1. Open your service in the Render dashboard, then **Environment → Secret Files → Add Secret File**.
2. Filename: `google-service-account.json`. Contents: open the JSON file in Notepad, copy everything,
   and paste it. Click **Save**.
3. Click **Manual Deploy → Deploy latest commit**, or wait for the next deploy.

`render.yaml` already sets `GOOGLE_SERVICE_ACCOUNT_FILE=/etc/secrets/google-service-account.json`,
which is where Render places secret files.

## 3. Create the sheet and share it

1. Open <https://sheets.new> to create an empty Google Sheet, and name it, e.g. `Household Expenses`.
2. In the app, go to **Administration → Google Sheets**. The page shows a robot e-mail address such as
   `household-sheets@household-expenses-123.iam.gserviceaccount.com`.
3. In the Google Sheet, click **Share**, paste that robot address, set it to **Editor**, untick
   *Notify people*, and click **Share**.

## 4. Switch it on in the app

On **Administration → Google Sheets**:

1. Paste the sheet's link (the whole address from the browser) into **Spreadsheet**.
2. Tick **Sync is on** and **Update the sheet automatically after every change**.
3. Tick **Keep one 'All Expenses' sheet** to get the single sheet with the automatic total. Tick
   **Also keep one sheet per month** if you want those as well.
4. Click **Save**, then **Test connection**. It should say *Connected to "Household Expenses"*.
5. Click **Dump everything now** once, to copy all existing expenses into the sheet.

From then on, every expense that is added, edited or deleted updates the sheet within a few seconds.

**Nightly refresh:** while sync is on, the whole sheet is also rewritten once a day at **12 AM IST**,
so it always matches the app even if an update was missed. The free Render plan sleeps when nobody
uses the site; the nightly refresh then runs at the next check after the server wakes up (within an
hour), still once per day.

## If something goes wrong

| Message | Fix |
|---|---|
| "The server has no Google key yet" | Step 2 isn't done, or the app wasn't restarted or redeployed afterwards. |
| "Could not connect: … permission" / 403 | The sheet isn't shared with the robot e-mail as **Editor** (step 3). |
| "Could not connect: … not found" / 404 | The link or ID in **Spreadsheet** is wrong. Paste the full address again. |
| "Google Sheets API has not been used in project …" | Step 1.3: enable the Google Sheets API, wait a minute, then try again. |
| Failed items in the queue | Fix the cause above, then click **Retry failed**. |

The sheet is a copy of the app's data. **Dump everything now** rewrites it from the app, so make
changes in the app rather than in the sheet.
