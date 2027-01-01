# Dropbox Setup

Media-sync signs in to Dropbox as an app of yours. You create the app once, let it use your account and give its credentials to media-sync. A free Dropbox account is enough.

1. **Create an app**:
   - Visit [Dropbox App Console](https://www.dropbox.com/developers/apps) and click `Create app`.
   - Choose `Scoped access`.
   - Choose `App folder`, so that media-sync can only use its own folder in `Apps`. Choose `Full Dropbox` only if files have to be stored elsewhere.
   - Give the app a name and click `Create app`.

2. **Set permissions**: on the `Permissions` tab, enable `files.content.write`, `files.metadata.read`, `sharing.write` and `sharing.read`, and click `Submit`. Do it before the next step, a token only has the permissions which were set when it was created.

3. **Copy the app key and secret** from the `Settings` tab.

4. **Get a refresh token** for your account. Save this script as `dropbox_token.py`:
   ```python
   from dropbox import DropboxOAuth2FlowNoRedirect

   flow = DropboxOAuth2FlowNoRedirect(
       input("App key: ").strip(), input("App secret: ").strip(), token_access_type="offline"
   )
   print("Open this page, allow access and copy the code:", flow.start())
   print("Refresh token:", flow.finish(input("Code: ").strip()).refresh_token)
   ```
   and run it:
   ```shell
   pip install dropbox
   python3 dropbox_token.py
   ```

The refresh token does not expire. Keep it and the app secret safe, together they give access to the files. If they leak, disconnect the app in the settings of your Dropbox account.

Then set up media-sync with the credentials, see [Using Dropbox backend](using.md#using-dropbox-backend).
