# Gmail integration

JobPilot can learn of employers' replies in two ways. It only reads. It never sends, changes or
deletes mail, and it does not change an application's status from a mail.

- **Gmail connection.** Google's API with the read-only scope. It needs your own Google OAuth client:
  set `GMAIL_CLIENT_ID` and `GMAIL_CLIENT_SECRET`, then connect under **Settings → System →
  Integrations**.
- **Mailbox in the JobPilot Chrome.** For an owner who has not connected Gmail. Switch it on in the
  card **Replies in the JobPilot Chrome** on the same screen.

Mails that are not linked to an application are under **Applications → Inbox**.

## Where the rest is

- How both readers work, what is stored, how mail is classified and when an alert goes out:
  [Gmail](architecture/gmail.md).
- The settings: [configuration](configuration.md#gmail-integration).
- The key that protects the stored token: [the encryption key](architecture/security.md#the-encryption-key).
- Routes: [API routes](reference/generated/api-routes.md).
