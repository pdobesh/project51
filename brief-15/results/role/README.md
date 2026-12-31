# The role of the agent, as AWS has it

What AWS IAM answered about `rl-data-agent`, one folder per day. The calls were made with the read-only identity of the lab, and the account
ID was masked before an answer was saved. Nothing else was changed.

| File | Call |
|---|---|
| `policy.json` | `aws iam get-role-policy --role-name rl-data-agent --policy-name rl-data-agent` |
| `inline.json` | `aws iam list-role-policies --role-name rl-data-agent` |
| `attached.json` | `aws iam list-attached-role-policies --role-name rl-data-agent` |

`bootstrap/tests/test_role_policies.py` compares them with the golden file of [Brief 14](../../../brief-14/bootstrap/tests/golden/rl-data-agent.json).
The trust policy was read too. It is not here, because it names a user of the account.
