# Banking account setup

## Open Banking

Open **Settings → Connectors**. Turn **Banking** on if you manage the
Environment, then select **Configure**.

## What you can do

Connect a bank account with read-only access. Bank approval may share account
details, balances and transactions. Banking reads account details for setup and
retrieves transactions when you sync a date range. You choose which transactions
to send to Finance. Banking cannot move money.

## Common tasks

### Connect a bank account

1. Select **Add bank** and choose the active operating company that owns the
   account.
2. Under **Find your bank**, choose the bank's country and select
   **Find business banks**.
3. Search by bank name, review the access details, and select **Connect**.
   Banking opens the bank page in a new tab. Approve access at the bank and
   return to Banking.
4. Review the accounts your bank approved. Choose **Link account** beside the
   account you want, even if only one appears. It then shows as **Connected**
   in **Connections**. If you close Banking before selecting, choose the same
   operating company to reopen your valid approval.

### Set up automatic sync

Open **Connections** and choose **Automatic sync** on the account. Choose **Daily** for reads at midnight UTC every day or **Weekly** for Monday at midnight UTC. Check the period shown and choose **Save changes**. Choose **Off** in the same place to stop automatic reads. You can close the browser. In local ERP, the local ERP service must be running for the Job to execute.

After a read, choose **Sync history** to review that account's periods and transactions.

### Send transactions to Finance

Under **Connections**, choose **Sync transactions** on the account you want to
review. Enter a date range and select **Sync and preview**.
Review the amount, dates, counterparty and payment references supplied by the
bank. Select **Submit booking to Finance** for each transaction you want Finance
to review.
Open **Finance → Bank reconciliation** to review what you selected.

### Disconnect an account

Open **Connections**, find the account, and choose
**Disconnect bank account**.

## Understand what you see

In **Connections**, read **Sync configuration** on the account's row. **Manual only** means you start each sync and choose its booking dates. **Next sync** shows **Not scheduled**. The row also shows when you linked the account and when its last sync finished, with the time zone. **Date unavailable** means Banking has no recorded timestamp. View saved accounting records in **Finance**.

When Banking shows that online connections are in test mode, the bank
authorization uses a simulated account.

## If something goes wrong

If the operating-company list is empty, add the company in
**Business Directory → Operating companies**. If Banking shows a pending
disconnect, retry from the same account.
