# fab-test in Azure DevOps, with telemetry

An Azure DevOps pipeline that tests a Power BI semantic model and report on every change. It records each result in Microsoft Fabric.

When you change anything under [sample/](sample/) on `main`, the pipeline runs three stages:

| Stage | What it does | Fails when |
|---|---|---|
| **Static analysis** | `fab-test bpa` checks the semantic model (Best Practice Analyzer). `fab-test pbir` checks the report (PBIR Inspector). | Either finds an error-level issue |
| **Publish and refresh** | Publishes the semantic model and report to a Fabric workspace, then refreshes the model | Publish or refresh fails |
| **DAX tests** | `fab-test pql-test` runs the model's DAX tests against the published model | Any test fails |

Each stage runs only if the one before it passed. Every `fab-test` step sends its result to an Eventhouse and/or Lakehouse, including failed runs. `fab-test` is installed from PyPI as [`cft-fab-test`](https://pypi.org/project/cft-fab-test/).

## What you need

- An Azure DevOps project
- A Fabric workspace on a Fabric or Premium capacity
- In that workspace (or any other): an **Eventhouse** with a KQL database, a **Lakehouse**, or both
- A **service principal** (Entra app registration with a client secret)

## Setup

### 1. Grant the service principal access

| Where | Grant |
|---|---|
| Fabric admin portal > Tenant settings | Enable *Service principals can use Fabric APIs* for the service principal (or a security group containing it) |
| Workspace that receives the model and report | **Member** or **Contributor** |
| Eventhouse KQL database | **Database Ingestor**. The first run creates the tables, which also needs **Database Admin**. Grant Admin for that run, or create them yourself with the KQL the run prints. |
| Lakehouse | **Contributor** on its workspace |

The DAX tests connect through the workspace's XMLA endpoint. That endpoint is enabled by default on Fabric and Premium capacities.

### 2. Put this repository in Azure Repos

In your project, choose **Repos > Import repository** and paste this repository's clone URL. You can also push a clone to a new Azure Repos repository.

### 3. Create the variable group

In **Pipelines > Library**, create a variable group named exactly `fab-test-telemetry` with these variables:

| Name | Value | Secret |
|---|---|---|
| `FABRIC_TENANT_ID` | Entra tenant ID | Yes |
| `FABRIC_SERVICE_PRINCIPAL_ID` | Application (client) ID | Yes |
| `FABRIC_SERVICE_PRINCIPAL_SECRET` | Client secret value | Yes |
| `FABRIC_WORKSPACE_ID` | GUID of the workspace that receives the model and report (from its URL: `/groups/<guid>/`) | Optional |
| `EVENTHOUSE_URI` | KQL database **Query URI**, `https://<cluster>.kusto.fabric.microsoft.com` | No |
| `EVENTHOUSE_DATABASE` | KQL database name | No |
| `LAKEHOUSE_WORKSPACE` | Lakehouse's workspace name or GUID | No |
| `LAKEHOUSE_NAME` | Lakehouse name or GUID | No |

Leave out the Eventhouse pair or the Lakehouse pair to send telemetry to just one destination. Each pair turns its destination on; there is no other switch.

### 4. Create the pipeline

1. **Pipelines > New pipeline > Azure Repos Git**, pick the repository, then **Existing Azure Pipelines YAML file** and choose `/azure-pipelines.yml`.
2. Select **Run**.
3. On the first run, select **Permit** when the run asks for access to the `fab-test-telemetry` variable group.

The pipeline runs on a Microsoft-hosted Windows agent because the BPA and PBIR Inspector tools ship as Windows binaries. If the run reports *No hosted parallelism has been purchased or granted*, request the free grant at <https://aka.ms/azpipelines-parallelism-request>.

The first run publishes `SampleModel` (semantic model and report) to the workspace. Every later run updates them in place.

## Run it: change the model and the report

1. Open `sample/SampleModel.pbip` in Power BI Desktop.
2. Change the **semantic model**. For example, select the `Current Date Time` measure in `_Measures` and edit its description.
3. Change the **report**. For example, edit a visual's title.
4. Save, then commit and push to `main`:

   ```powershell
   git add sample
   git commit -m "Update model and report"
   git push
   ```

The push starts the pipeline. Open the run to watch the three stages. Each stage publishes its result files as a pipeline artifact: `static-analysis` and `dax-tests`.

You can also edit the files under `sample/` directly in Azure Repos. Any commit to `main` that changes `sample/` starts a run.

### See a failure

Open `sample/SampleModel.SemanticModel/DAXQueries/Example.DEV.Tests.dax` and change `4636` to `4637` on both lines. Commit and push to `main`. Static analysis and publish pass, and **DAX tests** fails. The failure is still recorded in telemetry with `status` `failed`. Change it back to fix the run.

An error-level BPA or PBIR finding stops the run at **Static analysis**, so nothing is published.

## See the telemetry

Records from BPA and PBIR go to the `fabric_static_analysis` table. Records from the DAX tests go to `fabric_dynamic_analysis`. Each table has one `Data` column that holds the whole record. Query them in the KQL database:

```kusto
union isfuzzy=true fabric_static_analysis, fabric_dynamic_analysis
| where tostring(Data.origin) == "azure-devops"
| project Timestamp = todatetime(Data.timestamp),
          Analyzer  = tostring(Data.analyzer),
          Artifact  = tostring(Data.artifact_name),
          Status    = tostring(Data.status),
          Errors    = toint(Data.error_count),
          Warnings  = toint(Data.warning_count),
          Branch    = tostring(Data.branch),
          Commit    = tostring(Data.commit_sha),
          Run       = tostring(Data.workflow_run_id),
          Actor     = tostring(Data.actor)
| order by Timestamp desc
```

`Run` is the Azure DevOps build ID. `Actor` is the email of the person who triggered the run. The full findings are in `Data.results`.

In the Lakehouse, each run writes `Files/fab-test-telemetry/<table>/<run_id>.jsonl`. Telemetry never changes a run's outcome. If delivery fails, the step log says why, and so does `telemetry_error` in the `run.json` result file.

## How it works

| File | Purpose |
|---|---|
| [azure-pipelines.yml](azure-pipelines.yml) | The three stages. It maps Azure DevOps build variables onto the names `fab-test` reads for each record's repository, branch, commit, run and actor, and sets `AZURE_DEVOPS=true` so `origin` is `azure-devops`. |
| [requirements.txt](requirements.txt) | `cft-fab-test` with its Eventhouse and Lakehouse extras, pinned exactly because it is a pre-release |
| [fab-test.yml](fab-test.yml) | `fab-test` settings. `artifact_dir: sample` points it at the sample project. |
| [deployment/deploy.py](deployment/deploy.py) | Publishes the model and report with [`fabric-cicd`](https://pypi.org/project/fabric-cicd/), then refreshes the model through the Power BI REST API and waits for the refresh to finish |
| [sample/](sample/) | A PBIP project: semantic model in TMDL, report in PBIR, DAX tests in `SampleModel.SemanticModel/DAXQueries/*.Tests.dax` |

The DAX test stage runs `fab-test pql-test --env DEV`, which picks up every `*.DEV.Tests.dax` file. To test your own project, replace `sample/` and change `SampleModel` in `deployment/deploy.py` and `azure-pipelines.yml`.

## Run locally (optional)

Run the same checks on your machine before you push. You need Python 3.12 or later. BPA needs Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
az login                # or set FABRIC_TENANT_ID, FABRIC_SERVICE_PRINCIPAL_ID, FABRIC_SERVICE_PRINCIPAL_SECRET in .fab-test/.env
fab-test doctor         # what is ready, per analyzer and per telemetry destination
fab-test bpa
fab-test pbir
```

A local run sends telemetry only if you set the `EVENTHOUSE_*` or `LAKEHOUSE_*` variables in your shell, or the `telemetry:` section in `fab-test.yml`. It records `origin` as `local`.

## AI agent skills

The `fab-test` CLI reference is installed for AI assistants in `.claude/skills/fab-test/` and `.github/instructions/fab-test/`. After upgrading `cft-fab-test`, reinstall them with `fab-test skill --install claude --force` and `fab-test skill --install copilot --force`.
