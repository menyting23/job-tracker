# Privacy Policy: job-tracker

_Last updated: 4 December 2026_

job-tracker is a personal, single-user tool. Its only user is the repository owner.

## What data is accessed
With the owner's consent, the app uses the Gmail API with the read-only scope
(`https://www.googleapis.com/auth/gmail.readonly`). It only reads LinkedIn job-alert emails
(`from:jobalerts-noreply@linkedin.com`) to extract job titles, company names, locations and job links.

## How data is used and stored
- Extracted job details are stored in the owner's private database and used only to score openings
  against the owner's CV and send the owner a daily notification.
- Full email contents are not stored.
- No data is sold, shared with third parties or used for advertising.
- Job titles and descriptions (not email contents) may be sent to an LLM API to score how well
  they match the owner's CV.

## Google API Services User Data Policy
The app's use of information received from Google APIs adheres to the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements.

## Revoking access
Access can be revoked at any time at https://myaccount.google.com/permissions.

## Contact
Open an issue at https://github.com/menyting23/job-tracker/issues.
