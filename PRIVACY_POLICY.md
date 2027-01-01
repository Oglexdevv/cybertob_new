# Cybertob Privacy Policy

**Last updated:** 9 November 2026

**Applies to:** the free, invite-only Cybertob beta at `cybertob.com` and
`api.cybertob.com`.

Cybertob is a personal, non-commercial project run by one individual
operator. This policy explains what the beta processes, why, how long it is
kept, and the choices you have. It is meant to be read, not to hide things
in legal language.

## 1. Who is responsible for your data

The data controller is **CyberLex**, the operator of Cybertob. There is no
company, no advertising business and no data broker behind it.

For privacy or security questions, contact **alexdev.greek@gmail.com**. The
in-app controls also let you export or delete your data at any time.

The operator can technically access the server, database and uploaded files.
Cybertob is not end-to-end encrypted. Please do not use it for secrets you
would not trust the operator with. Do not send passwords, payment card
numbers, government ID numbers, health records or other sensitive personal
data.

## 2. What the beta processes

| Data | What it includes | Why it is needed |
|---|---|---|
| Account | Username, password (stored only as a one-way hash), two-factor authentication secret and backup codes (stored securely), account settings | To create and protect your account |
| Conversations | Your messages and Cybertob's replies | To answer you and keep a coherent history |
| Memory | Facts you ask Cybertob to remember, and a private index used to find relevant past context | To personalise later answers |
| Uploads | Files you upload, their extracted text and metadata | To answer questions about your files |
| Sessions | Refresh-token records, device name, browser user-agent, IP address, timestamps | To keep you logged in, show sessions and detect theft |
| API keys | A one-way hash of each key, its safe prefix, a label you choose, and created/last-used dates | To let a script or business tool ask questions without a browser session |
| Usage | Daily message counts, search counts, queue status | To enforce fair-use quotas |
| Security events | Login successes/failures, lockouts, token refreshes, exports, deletions, IP address, event details | To detect abuse and investigate incidents |
| Invite records | Invite code (stored securely), expiry, a private note, and the username that used it | To run the invite-only beta |
| Answer feedback | Your thumbs-up/down rating, optional note, and the rated message | To understand answer quality, only when you choose to give feedback |
| Technical data | IP address, user-agent, request path, error type, bot-protection signals | To serve the site, prevent abuse and fix faults |

Chat message text is **not** written to the server's log files. The server
logs contain technical events and may contain your username; IP addresses
and tokens are redacted before they reach the log file. Cybertob does not
collect an email address for your account.

This policy describes the categories of data and the categories of
providers that receive it. It does not publish the internal security
configuration; that detail can be shared privately with a professional
assessor using the contact address in section 13.

## 3. Why we process it, and the lawful basis

Under the GDPR, each purpose needs a lawful basis:

- **Providing the service (contract, Article 6(1)(b)).** Creating your
  account, storing your conversations, memory and files, running the AI
  model, and keeping you logged in.
- **Security and abuse prevention (legitimate interests, Article
  6(1)(f)).** Rate limits, login lockout, the audit log, bot protection and
  encrypted backups. The beta is a small shared machine; these controls are
  necessary to keep it available and safe.
- **Legal obligations (Article 6(1)(c)).** Responding to a valid legal
  request, or keeping records required by law.
- **Consent.** The beta sends no marketing and uses no advertising or
  analytics trackers, so it does not rely on consent for those things.
  Optional thumbs-up/down feedback and its optional note are stored only
  when you choose to submit them. If marketing or analytics ever changes,
  you will be asked first.

Cybertob does **not** sell your data, share it with advertisers, or use your
conversations or answer feedback to train a model. The local model processes
your text to produce a reply; it does not learn from it.

## 4. AI, search and other services

**The AI model runs locally.** Cybertob runs an open-source model on the
operator's own machine. Your messages are not sent to a third-party AI
provider. Cybertob is an AI system: its replies are generated, can be wrong,
and are not a human's advice.

**Web search uses a self-hosted search service.** When a question needs a
current answer, the search query is sent to that service on the same
machine. It then forwards the query to the public search engines configured
for it. Those engines have their own privacy policies. Cybertob caches
search results locally and keeps synthesized answers for a limited time
(see section 6). When page reading is enabled, the top result pages may
also be fetched and their main text extracted to support the answer; only
the host and HTTP status of those fetches are logged.

**Shared answers are limited and optional.** To avoid repeating the same
search for every person, Cybertob may keep a synthesized answer for a
limited time and reuse it for an identical question. Questions that look
personal are never stored in, or answered from, this shared cache. You can
turn the shared cache off in your account settings; your searches are then
answered normally but never read from or written to it. The operator can
also clear the shared answer cache at any time.

**Weather uses a weather data service.** Weather is enabled in this beta.
Place names are resolved locally from a bundled dataset; only coordinates
rounded to two decimal places (about 1 km) are sent to the service. The
place name itself is not sent.

**A delivery and security provider** supplies the domain, network delivery
and bot protection. It processes IP addresses, request metadata and
challenge signals as part of delivering and protecting the site. Its own
privacy policy applies to that processing.

There are no third-party analytics, advertising pixels, social plug-ins or
third-party font requests.

## 5. Cookies and browser storage

Cybertob uses only what is needed to keep you signed in and to protect the
site:

- **A session cookie.** It holds your sign-in token for up to 7 days.
  Scripts on the page cannot read it, it is sent only over HTTPS to this
  site, and it is not attached to requests coming from other sites. It is
  set at login and cleared at logout.
- **Security cookies set by the delivery provider.** They may be set when
  it checks that a request is not automated. They are strictly necessary
  for security.
- **The bot-protection challenge** may store security signals in your
  browser while it checks the login and signup forms.

There are no analytics, advertising or preference-tracking cookies. The
frontend does not store access tokens or refresh tokens in `localStorage`;
the access token lives in memory for the current page only.

## 6. How long data is kept

| Data | Retention |
|---|---|
| Account, conversations, memory, uploads | Until you delete the item or your account |
| Refresh tokens | Up to 7 days, or until logout/revocation; deleted with the account |
| API keys | Until you revoke the key or delete your account; only a one-way hash is stored |
| Audit log (username, IP, security events) | 90 days, then pruned automatically |
| Daily message usage counters | 35 days, and deleted immediately with the account |
| Answer feedback | Until you remove it or delete your account; included in your export |
| Raw search cache | 24 hours, then pruned automatically |
| Shared synthesized answers | 7 days, then pruned automatically |
| Claim verification records | 90 days, then pruned automatically |
| Encrypted backups | 14 days, then deleted by the backup rotation |
| Server log files | Rotated by size (about 20 MB total), not by date; no chat text |
| Delivery-provider request logs | Controlled by that provider's own retention settings |

**Account deletion.** Deleting your account removes your login, conversations,
memory, uploads, uploaded files on disk, the private memory index, sessions,
personal API keys, daily usage counters and answer feedback immediately. It
also removes the link between your username and any invite code. Two honest
exceptions remain:

1. **Audit log:** security entries containing your username and IP address
   are kept for up to 90 days for incident investigation, then pruned.
2. **Backups:** an encrypted backup made before deletion may still contain
   your data for up to 14 days, until it is rotated out. Backups are
   encrypted and are only opened for disaster recovery.

The shared search caches in the table above are not linked to your account
and exclude questions that look personal, so they cannot be individually
erased. They expire within their retention window, and the operator can
clear the shared answer cache at any time.

## 7. Who can see your data

The operator can access the server and database. Data is shared only with
the service providers described in section 4, and only as needed to run the
service:

- the delivery and security provider;
- the search engines queried through the self-hosted search service, when
  web search is used;
- the weather data service, when weather is requested.

Data may also be disclosed if the operator is legally required to do so, or
if it is necessary to investigate an attack or protect the service and its
users. It is never sold.

## 8. International transfers

The machine that holds the primary database is in the European Union. Some
service providers process data outside the EU:

- the delivery provider operates a global network and may process request
  data in other countries under its data-processing terms and standard
  contractual clauses;
- the weather data service is in Switzerland, which the EU recognises as
  providing adequate protection;
- public search engines may process queries outside the EU under their own
  terms.

No other international transfers are made by Cybertob itself.

## 9. Security

Cybertob uses HTTPS, two-factor authentication, rate limits and login
lockout, and encrypted backups.

The operator does not publish a more detailed description of the security
setup. That is a deliberate choice: a public list of exact components,
versions and internal paths is a map for an attacker and does not help you
protect your account. If you are doing a professional security or privacy
assessment, ask using the contact address in section 13 and the necessary detail can be
shared privately.

No system is completely secure. If you find a vulnerability, please report
it using the contact address in section 13 rather than testing it against other users.
If a breach occurs that is likely to put your rights at risk, the operator
will notify the relevant supervisory authority within 72 hours where the law
requires it, and will tell affected users without undue delay.

## 10. Your rights

You have the right to:

- **Access** a copy of your data. Use **Export my data** in the app, or ask
  using the contact address in section 13. The export includes your answer
  feedback and uploaded files' extracted text as well as the other categories.
- **Correct** inaccurate data. You can ask Cybertob to forget or correct a
  remembered fact, or contact the operator.
- **Delete** your account and its content with **Delete account** in the
  app. The retention exceptions are described in section 6.
- **Restrict or object** to processing based on legitimate interests.
- **Portability**: the export is a machine-readable JSON file.
- **Complain** to a supervisory authority. You may complain to the data
  protection authority in your country of residence.

To exercise a right, use the in-app controls or contact
**alexdev.greek@gmail.com**. We may ask you to verify that you control the
account. We aim to respond within one month; complex requests may take
up to two months longer, and we will tell you if that happens.

Cybertob does not make automated decisions with legal or similarly
significant effects about you. AI replies are information, not decisions
about your account.

## 11. Children

The beta is for adults aged 18 or over. It is not directed at children. If
the operator learns that an account belongs to someone under 18, the account
will be closed and its data deleted.

## 12. Changes to this policy

This policy may change as the beta develops. The date at the top will be
updated, and material changes will be announced in the app before they take
effect. Continuing to use Cybertob after a change means you accept the
updated policy.

## 13. Contact

Contact **CyberLex** at **alexdev.greek@gmail.com**.
