# TicketRouter - Recovery Runbook

## Purpose
Restore TicketRouter after a Google Colab runtime reset without
retraining or redeploying the production model unnecessarily.

## Services and locations

- GitHub: https://github.com/yampallachaithra2008-create/TicketRouter-FDE-MLOps
- Branch: main
- Backend: https://ticketrouter-backend-29gw.onrender.com
- Frontend: https://ticketrouter-frontend-ha9j.onrender.com
- API documentation: https://ticketrouter-backend-29gw.onrender.com/docs
- DVC remote: Google Drive /MyDrive/ticketrouter-dvc
- MLflow tracking database: Google Drive backup, when available.

## Recovery procedure

1. Open TicketRouter_Recovery.ipynb in Google Colab.
2. Run the Google Drive mount cell and authorize access.
3. Clone or update the GitHub repository.
4. Restore the DVC remote configuration to the mounted Drive path.
5. Install project dependencies.
6. Run `dvc pull data/prepared` to restore prepared datasets.
7. Verify the reference monitoring CSV.
8. Run `python -m src.monitor`.
9. Inspect generated reports under `reports/`.

## Important

- Do not commit credentials, tokens, .env files, or local databases.
- Do not commit the model ZIP from the release/ directory.
- Do not commit generated reports.
- Keep the DVC cache in Google Drive.
- The DVC remote path in .dvc/config must be configured for the
  current Colab environment.
- The Render free filesystem is ephemeral. Production ticket
  persistence needs a durable database before relying on long-term
  monitoring.
- The current monitoring baseline is derived from 17,026 training
  records and contains only text_length, word_count, and queue.
- The current monitoring experiment used synthetic production tickets.
  Its drift result is not proof of production model degradation.

## Production endpoints

Health:
https://ticketrouter-backend-29gw.onrender.com/health

Tickets:
https://ticketrouter-backend-29gw.onrender.com/api/tickets

API documentation:
https://ticketrouter-backend-29gw.onrender.com/docs
## CI Failure and Root Cause

### Failure observed

The GitHub Actions workflow `TicketRouter Evidently Monitoring` failed while running:

`python -m src.monitor`

The backend API returned HTTP 200, but the response contained zero tickets:

```json
{
  "count": 0,
  "tickets": []
}
```

The monitoring script stopped with:

`RuntimeError: No production tickets available.`

### Root cause

The backend was reachable, but no production tickets were available in its database. The monitoring script requires ticket records to calculate data drift.

### Resolution and prevention

- Confirm that the backend health endpoint and tickets API are accessible.
- Ensure production tickets are stored in persistent storage.
- Run monitoring again after production ticket records become available.
- Do not interpret the local synthetic-data drift report as proof of production model degradation.

**Status:** Root cause identified. Production monitoring requires persistent ticket data before the scheduled workflow can complete successfully.
