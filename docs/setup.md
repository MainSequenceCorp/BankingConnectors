# Banking account setup

## Open Banking

Open **Settings → Connectors**. Turn **Banking** on if you manage the
Environment, then select **Configure**.

## What you can do

Connect a bank account with read-only access. Bank approval may share account
details, balances and transactions. Banking reads account details for setup and
retrieves transactions when you sync a date range. You can send selected
transactions to Finance or enable vendor reconciliation for a bank account.
Vendor reconciliation records accounting for money already moved by the bank.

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
Open **Finance → Bank reconciliation** to review what you selected. Enrolled
booked debits show their status and **Open charge review** after a sync.

### Review vendor charges

1. Open **Reconciliation** and select the bank account. Choose
   **Reconciliation settings** to enable **Manual review**, **Automatic
   registration**, or **Automatic exact matches** on the current consent.
   Bank sync has its own schedule in **Accounts**.
2. Sync the date range from **Accounts**, then open a charge in **Reconciliation**.
   Use **Analyze charge** to register a saved debit with Finance under manual
   enrollment. **Automatic registration** does this in the background.
3. Confirm the vendor. For a specific recurring bank descriptor, choose
   **Remember this merchant mapping** to reuse the vendor on later charges.
   A merchant mapping still leaves each charge with its own bill decision.
4. Choose a posted bill and enter an allocation amount. For a split, enter the
   amount against each bill. You can use a compatible existing vendor payment
   or create a new payment. Choose **Confirm allocation** when the proposal
   matches the bank evidence. A partial charge stays in the review queue.
5. For **Awaiting bill**, use **Recheck bills** after the bill posts. For a
   technical failure, use **Retry** to recover the same Finance request.
   Use **Completed** in the queue to review past outcomes.

**Automatic exact matches** can settle only a unique eligible bill with a
trusted bank reference and a full matching balance. Ambiguous bills and
duplicate bookings stay open for review. You can record a non-bill purpose
such as a fee or internal transfer without creating a vendor payment.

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
