# ADR 0003 · Scheduled bank transaction sync

**Status** Accepted · **Date** 2026-11-23

## Decision

Banking owns **one Transaction Sync platform Job per connector Environment**. It runs at **00:00 UTC every day**. Each linked account can subscribe to daily reads, weekly reads, or leave automatic sync off. Weekly reads run on Monday. The user's choice changes the account's subscription in Banking. The Job count and platform schedule stay fixed as accounts are added.

| Subscription | When the shared Job reads the account | Logical transaction period |
| --- | --- | --- |
| Off | Only when the owner chooses **Sync transactions** | The owner supplies the dates for a one-time read. |
| Daily | Every day at 00:00 UTC | Previous midnight through the current midnight. |
| Weekly | Monday at 00:00 UTC | Previous Monday at midnight through the current Monday at midnight. |

Each logical period includes its start and excludes its end. A Tuesday run that starts at 00:07 UTC still covers Monday 00:00 UTC up to Tuesday 00:00 UTC. UTC boundaries stay fixed throughout the year.

## Where to set automatic sync

Open **Settings → Connectors → Banking → Configure → Connections**. Each manageable connected account has an **Automatic sync** action beside **Sync configuration** in the SDK list. The editor identifies the account by its masked label and shows its current choice on desktop and phone. Linking ends at Connections with automatic sync off.

1. Choose **Off**, **Daily** or **Weekly**. Banking shows the next read and its calculated period before saving.
2. Choose **Save changes** to authorize read-only retrieval for this account. The row shows the saved frequency, UTC time, and next occurrence. **Cancel** discards edits. A failed save leaves the editor open with an explanation.
3. Reopen **Automatic sync** to change the frequency or save **Off**. Completed read history stays available. Viewing settings and saving a future subscription make no bank transaction request.

**Linked on** shows when the account was linked. **Last sync** shows the most recent successful read. **Sync history** shows completed scheduled periods and their transactions available for review. **Next sync** shows the next due boundary or a deferred or paused state. The historical-link fallback is **Date unavailable**. A connected account with automatic sync off shows **Manual only** and **Not scheduled**. Sending a transaction to Finance remains an explicit user action. [Banking setup](../setup.md)

## Platform Job and local ERP

The Banking workflow declares the standalone Job outside deployment steps. Its platform schedule is `0 0 * * *` in UTC. Editing a subscription requires Banking configuration access and active account ownership. The platform Job calls Banking using its own workload identity. Banking verifies the Environment and the identity of the workflow Job on the current branch. The Job visits due subscribers in batches so an account setting never creates a platform resource. Local ERP launches the same Job entry point in a separate process against verified local SQLite while the local service is running. Both paths work with the browser closed. [Platform workflow](../../.mainsequence/workflows/connector.yaml) · [Job entry point](../../jobs/transaction_sync.py)

## Windows, retries and review

- On the first read, derive the preceding boundary from the selected frequency. Keep subsequent boundaries in durable storage with the account's grant generation. Disabling a subscription stops future reads. A replacement grant starts with automatic sync off.
- Process missed windows oldest first. A frequency change preserves windows already due. After they complete, bridge the previous boundary to the first new occurrence. Conditional writes protect subscription edits, disable and disconnect against stale workers.
- A stable request identity covers the grant generation and boundary pair. Publish the completed run, its observations, the completion time and the advanced window in one transaction. A complete empty read advances the window. Failed or partial reads retain it. Honor the provider's unattended read allowance and defer the same window after a quota refusal.
- Verify the owner's current ERP access and bank consent before reading and before publishing. Pause for expired consent. Keep provider credentials inside Banking.
- Distyra supplies inclusive booking dates. Fetch overlapping calendar dates with a bounded lookback for late bookings. A booking date alone cannot reconstruct an exact midnight account snapshot. Retain the original date, skip repeated stable identities with unchanged evidence, and keep changed evidence for correction review. [Distyra adapter](../../providers/distyra/banking_provider_distyra/__init__.py) · [Banking and Finance responsibilities](0002-distyra-connect-provider.md)

## Acceptance checks

- Save daily and weekly subscriptions on independent accounts. Verify the first and next UTC boundaries, a late run, a frequency change with overdue windows and a switch to Off. Reopen settings and verify the saved choice.
- With a simulated bank and verified local MetaTables, subscribe in Chromium, close Chromium, advance the isolated worker clock beyond the due time and observe the scheduled process. Check the provider's date range and the stored window. Opening the UI, retrying a completed period and accounts with future due times must not initiate a transaction fetch.
- Validate the single Job declaration against the platform. Verify the Job can read due subscriptions through the authenticated Banking API before production rollout.
