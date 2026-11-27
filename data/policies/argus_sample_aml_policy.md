# SAMPLE Internal AML Transaction-Monitoring Policy (Fictional "Argus Demo Bank")

**This is a fictional sample written for the Argus AI demo. It is not the policy of any real institution and is not legal or compliance advice.** Licensed MIT with this repository. Thresholds mirror the defaults in `src/argus/config.py`.

## 1. Purpose and scope

This policy tells transaction-monitoring analysts how to review alerts raised by the automated rules engine. It applies to all retail and small-business deposit accounts. Alerts are produced only by approved detection rules and models. Automated assistants may summarise evidence but never close, approve, or escalate an alert on their own; every disposition requires a named analyst or manager.

## 2. Alert review standard

An analyst must review the flagged transactions, the account's recent history, the customer profile, and relevant regulatory guidance before recording a decision. Every statement in a case narrative must be traceable to a specific transaction, account record, or cited guidance passage. Narratives must use neutral language such as "may indicate" or "is consistent with" and must never state that a customer is guilty of a crime.

## 3. Structuring

Cash deposits between 90 percent and 100 percent of the 10,000 dollar currency transaction report threshold are reviewed when four or more occur within five days and their sum exceeds the threshold. Analysts should check whether the customer's occupation or business explains frequent cash handling, for example a documented cash-intensive business, before escalating.

## 4. Rapid movement of funds (pass-through)

An inflow of at least 20,000 dollars followed by outflows of 90 percent or more of that amount within 24 hours is reviewed as possible pass-through activity. Analysts should note the counterparties, whether the outgoing transfers go to new payees, and whether the pattern repeats.

## 5. Funnel and fan-in activity

Ten or more distinct senders paying into one account within seven days is reviewed as possible funnel or money-mule activity. Merchant accounts that receive many small customer payments are an expected exception when the business profile supports them.

## 6. High-risk geographies

Transfers that involve a jurisdiction on the bank's high-risk country list (sanctioned or comprehensively embargoed jurisdictions, and jurisdictions under increased monitoring) require enhanced review and manager sign-off regardless of amount.

## 7. Abnormal velocity and dormant accounts

A sudden, large increase in the number of transactions compared with the account's own history, or activity on an account with no customer-initiated transactions for 180 days or more, requires review of the customer's stated purpose for the account and any recent changes in contact details.

## 8. Dispositions

Analysts choose one of four actions: approve the recommended disposition, reject it, escalate the case to a manager or investigations team, or request more information. Escalated cases that a manager confirms as suspicious are referred for suspicious activity report (SAR) consideration; US rules generally require a SAR to be filed within 30 calendar days of initial detection of facts that may constitute a basis for filing.

## 9. Record keeping and audit

All alerts, investigation narratives, analyst actions, and configuration changes are recorded in an append-only audit trail and retained for at least five years.
