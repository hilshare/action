# The terms of the HILShare service

These terms apply to the HILShare service at https://hilshare.dev. Anmol
Kathail operates the service. A submission of a job accepts these terms.

## The service

- The service is free, and it has no warranty. It runs on five boards on one host, and it can stop
  at any time.
- A result is advisory. Do not use a result as the only check on code that can cause harm.
- The operator can refuse any job and any account, with no notice.
- Do not load the status page or `/v1/status` from a script more than one time each 60 s. The data
  changes one time each minute, and each load uses the daily request limit that all users share.
- The operator is not liable for a loss that comes from the service or from a result.

## Your app

- You must have the right to run the app that you submit.
- Do not submit an app that attacks the board, the kernel, the host or the service.
- Do not print a secret from your app. The log goes to your workflow run and stays in the service
  for 2 hours.
- The host installs your app on the board, so the operator can read it while the job runs.
- The app stays in the flash of the board until a later job installs over it.

## What the service stores

| Data | Time |
|---|---|
| The TAB | Until one minute after the job ends. A cancel deletes it at once |
| The owner ID, the repository name, the board, the times, the exit code and the install count of a job | 25 hours from the end of the job |
| The actor ID, the event name, the Git ref, the commit SHA and the workflow ref of the OIDC token of a job | 25 hours from the end of the job |
| The log, the JUnit file and the step summary of a run | 2 hours from the end of the job |
| The job, the TAB, the log, the JUnit file and the step summary of a run that ended at exit code 11, a kernel panic | Until the operator examines the job |
| The ID of the job that gave an account its 10th kernel panic of a UTC day | Until the operator clears the hold of the account |
| The owner ID and the creation time of the owner account, from the GitHub users API | With no time limit |
| The ID of each OIDC token | Until 2 minutes after the token expires |

The status page and its JSON form at `/v1/status` are public. They show the first 8 characters of
each job ID, the host, the board, the times, the wait, the exit code, the number of installs and the
counts of the last 24 hours, and the all-time totals of runs and users. They show no repository
name and no owner.

Cloudflare carries each request and holds the data of the service. GitHub issues the OIDC token and
the account data.

## Contact

Open an issue on [hilshare/action](https://github.com/hilshare/action/issues). To remove your data
before its time, email privacy@hilshare.dev with your owner ID. Do not put a secret in an issue.
