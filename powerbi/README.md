# Power BI dashboard setup

The pipeline exposes dashboard-ready PostgreSQL tables and views. No `.pbix` file is required to reproduce the report, and no company data is embedded in this repository.

## 1. Connect

1. Open **Power BI Desktop → Get data → PostgreSQL database**.
2. Use server `localhost:5433` and database `plm_monitoring` (the port is `WAREHOUSE_PORT` if you changed it).
3. Enter the local database credentials from `.env`.
4. Choose **Import** for the small daily demo dataset. DirectQuery also works, but Import is faster for a portfolio demonstration.
5. Load:
   - `daily_dispatcher_metrics`
   - `daily_region_metrics`
   - `latest_dispatcher_health`
   - `daily_data_quality`
   - optionally `latest_job_states` for a job-level drill-through page

Power BI may require the Npgsql PostgreSQL connector. If your organization already supplies it, use its approved version.

## 2. Prepare the model

Set these data types explicitly:

| Column | Type |
|---|---|
| `metric_date` | Date |
| all `*_jobs` and queue columns | Whole number / decimal as appropriate |
| `failure_rate_pct`, `initial_backlog_pct` | Decimal number, displayed with `%` only if divided by 100 |
| duration and throughput columns | Decimal number |

The stored rate values are **percentage numbers**, so `8.25` means 8.25%, not the decimal fraction 0.0825. The DAX measures recompute rates from job counts rather than averaging daily percentages.

Create a date table and relate `Calendar[Date]` to each fact table's `metric_date`:

```DAX
Calendar =
CALENDAR (
    MIN ( 'daily_dispatcher_metrics'[metric_date] ),
    MAX ( 'daily_dispatcher_metrics'[metric_date] )
)
```

Mark it as a date table. Keep `latest_dispatcher_health` disconnected for the current-health page because it already contains the latest day per dispatcher.

## 3. Build three report pages

### Operations overview

- **Cards:** Total Jobs, Completed Jobs, Terminal Jobs, Failure Rate %, Throughput / Hour.
- **Line chart:** date on the axis; total and completed jobs as values.
- **Stacked column chart:** date on the axis; completed, terminal, initial, and translating jobs as values.
- **Map or bar chart:** region with total jobs and failure rate.
- **Slicers:** Calendar date and region.

### Dispatcher health

- **Table:** dispatcher, region, health status, health reason, terminal jobs, failure rate, initial backlog, maximum queue depth, average and p95 duration.
- **Conditional formatting:** red for `CRITICAL`, amber for `WARNING`, green for `HEALTHY`.
- **Bar chart:** terminal jobs by dispatcher, sorted descending.
- **Scatter chart:** average queue depth on X, average duration on Y, total jobs as bubble size, dispatcher as legend.
- Use `latest_dispatcher_health` for the current table and `daily_dispatcher_metrics` for trends.

With the bundled synthetic data, `dispatcher-ASWS-08` should stand out for terminal failures and `dispatcher-ASSS-05` for initial-state backlog. These are intentional test scenarios, not real production findings.

### Pipeline data quality

- **Cards:** records read, valid records, rejected records, rejection rate.
- **Line/column chart:** daily valid versus rejected records.
- **Drill-through (optional):** query `rejected_records` to inspect source file, source row, error messages, and raw JSON.

## 4. Validate the report

Run `powerbi/dashboard_queries.sql` in a PostgreSQL client and reconcile a day's totals with the Power BI visuals. In particular, verify that:

- total jobs equals completed + terminal + initial + translating for each dispatcher/day;
- the overall failure rate is terminal jobs divided by total jobs, not an average of dispatcher percentages;
- rerunning the same pipeline does not double the dashboard totals;
- rejected records do not appear in conversion-job totals.
