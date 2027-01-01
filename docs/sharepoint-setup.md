# SharePoint Setup

Media-sync signs in to Microsoft 365 as an app of its own, not as a person. You register the app once and let it use a single SharePoint site. For steps 3 and 4 you need an administrator of your Microsoft 365.

1. **Register an app**:
   - Visit [Microsoft Entra admin center](https://entra.microsoft.com), go to `App registrations` and click `New registration`.
   - Give the app a name, e.g. `Mergin Maps media-sync`, keep `Accounts in this organizational directory only` and leave the redirect URI empty. Click `Register`.
   - Copy `Application (client) ID` and `Directory (tenant) ID` from the overview page.

2. **Create a client secret**: in the app, go to `Certificates & secrets`, click `New client secret` and choose when it expires. Copy its `Value` straight away, it is not shown again. When the secret expires, media-sync cannot sign in anymore, so make a note to create a new one in time.

3. **Set the permission**:
   - In the app, go to `API permissions`, click `Add a permission`, `Microsoft Graph` and `Application permissions`.
   - Choose `Sites.Selected` and click `Add permissions`. This permission on its own gives access to nothing, the site is added in the next step.
   - Click `Grant admin consent`.

4. **Let the app use your site**. An administrator does it in [Graph Explorer](https://developer.microsoft.com/graph/graph-explorer), signed in and with consent to `Sites.FullControl.All` there:
   - Get ID of the site, for `https://contoso.sharepoint.com/sites/Surveys` it is `id` in the answer to:
     ```
     GET https://graph.microsoft.com/v1.0/sites/contoso.sharepoint.com:/sites/Surveys
     ```
   - Allow the app to write to the site:
     ```
     POST https://graph.microsoft.com/v1.0/sites/<site-id>/permissions

     {
       "roles": ["write"],
       "grantedToIdentities": [
         {"application": {"id": "<client-id>", "displayName": "Mergin Maps media-sync"}}
       ]
     }
     ```

Keep the client secret safe, together with the IDs it gives access to all files on the site. If it leaks, delete it in `Certificates & secrets`.

Then set up media-sync with these settings, see [Using SharePoint backend](using.md#using-sharepoint-backend).
