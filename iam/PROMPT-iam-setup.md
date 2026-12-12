# Week 38 IAM setup (paste everything below into a fresh Claude Code session with Claude in Chrome on)

the author has approved creating one IAM user and one IAM role on his AWS account (`thecoderlog`) for the week 38 test
(classic Lambda vs Lambda Web Functions, in US East (Ohio), us-east-2). You own getting these made and checked. Do only
the steps below, in Chrome and in this Mac's terminal; they need no further approval. Rules: never read, print, copy or
screenshot a secret access key (only click "Download .csv file"); never put keys in ~/.aws; don't delete or change
anything else in the account (week 37's users `shop-ops`, `oncall-readonly`, its stack in us-west-2 and the Tokyo
`lwf38-probe` leftovers stay as they are); write the account id as <account> in anything you save. If something
outside these steps would need creating, changing or deleting, stop and ask him.

KIT = /Users/you/Desktop/dev/YouTube/video-studio/videos/2026-12-10-lambda-bill-test/04_scene/runs
NOTES = /Users/you/Desktop/dev/YouTube/video-studio/.transfer/w38-stage01/iam-setup.md

1. Chrome: open https://us-east-2.console.aws.amazon.com/cloudshell/home?region=us-east-2 in a new tab. If AWS asks
   him to sign in, ask him to sign in as the account owner and wait for him.
2. If CloudShell opens a terminal: paste the whole of KIT/iam/paste-into-cloudshell.txt into it (read the file from
   disk; paste it unchanged) and press Enter. Wait for the line `LWF38 IAM DONE`. Note the lines that start with
   `created`, `updated`, `user` and `---` (an "EntityAlreadyExists" line is fine).
   If CloudShell is blocked (last week it said "Your account verification is in progress") or doesn't start within
   3 minutes, do the same by hand in the IAM console instead:
   a. Policies > Create policy > JSON. Paste KIT/iam/lwf38-agent-policy.json with every `ACCOUNT` replaced by the
      12-digit account id (top-right account menu). Next. Name it `lwf38-agent`, tag `video` = `w38`. Create.
   b. Roles > Create role > Custom trust policy. Paste KIT/iam/lwf38-fn-trust.json unchanged. Next. Add no
      permissions. Next. Name it `lwf38-fn-role`, tag `video` = `w38`. Create role. Then open the role > Add
      permissions > Create inline policy > JSON, paste KIT/iam/lwf38-fn-policy.json with every `ACCOUNT` replaced
      by the account id, Next, name it `lwf38-fn`, Create policy.
   c. Users > Create user `lwf38-agent`, no console access, Next, Attach policies directly, pick `lwf38-agent`,
      Next, tag `video` = `w38`, Create user.
3. One access key: IAM > Users > lwf38-agent > Security credentials > Create access key > use case "Command Line
   Interface (CLI)", tick the confirmation > Next > Create access key > "Download .csv file" > Done. If the user
   already has an access key, stop and ask him (don't delete keys).
4. Terminal: `python3 "$KIT/iam/keys-from-csv.py"` (with KIT set as above). It finds the CSV in ~/Downloads, writes
   profile lwf38-agent into ~/.config/coderlog/w38/, moves the CSV there and prints only the last 4 characters of the
   key id. Don't open or print the CSV.
5. Terminal: `cd "$KIT" && bash w38.sh venv && .venv/bin/python iam/check-profiles.py`. It must end with
   `PROFILES OK` (IAM can take a minute to accept a new key: if it fails, wait 60 seconds and run it once more).
   Copy its output into NOTES; it also prints the classic Lambda concurrency quota and the Web Functions quota for
   us-east-2, which the kit needs.
6. Write NOTES: CloudShell or console, what was created (policy, role with its inline policy, user, attached policy),
   the key id's last 4, the check's output, anything odd (errors, extra screens). Close the AWS tabs you opened.
7. Finish with one line saying whether the setup worked, then a short recap he can read on its own (what was made,
   the two quotas, anything odd), and ask him to say "iam done" in the project thread.

Don't run `w38.sh setup`, `up` or anything else; he runs those himself.
