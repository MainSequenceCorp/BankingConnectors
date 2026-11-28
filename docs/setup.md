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
   in **Accounts**. If you close Banking before selecting, choose the same
   operating company to reopen your valid approval.

### Set up automatic sync

Select an account under **Accounts** and open its **Schedule** tab. Choose **Daily** for reads at midnight UTC every day or **Weekly** for Monday at midnight UTC. Check the period shown and choose **Save changes**. Choose **Off** in the same place to stop automatic reads. You can close the browser. In local ERP, the local ERP service must be running for the Job to execute.

After a read, choose **Sync history** to review that account's periods and transactions.

### Send transactions to Finance

Select an account, open **Transactions** and choose **Sync transactions**. Enter a date range and select **Sync and preview**.
Review the amount, dates, counterparty and payment references supplied by the
bank. Select **Submit booking to Finance** for each transaction you want Finance
to review.
Open **Finance → Bank reconciliation** to review what you selected.

### Disconnect an account

Select the account, open **Overview**, choose **Disconnect account** and confirm.

## Understand what you see

**Overview** shows when the account was linked. **Schedule** shows the saved frequency and next sync time. With automatic sync off, you can still sync a date range from **Transactions**. **Sync history** shows the last sync time and recent scheduled periods. **Date unavailable** means Banking has no recorded timestamp. View saved accounting records in **Finance**.

When Banking shows that online connections are in test mode, the bank
authorization uses a simulated account.

## If something goes wrong

If the operating-company list is empty, close Banking, open
**Settings → Operating companies**, and select **New record**. If Banking shows a pending
disconnect, retry from the same account.
