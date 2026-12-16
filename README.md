# fab-test in Azure DevOps, with telemetry

An Azure DevOps pipeline that tests a Power BI semantic model and report on every change. It records each result in Microsoft Fabric.

When you change a semantic model or report under [sample/](sample/) on `dev` or `main`, the pipeline runs three jobs in order:

| Job | What it does | Fails when |
|---|---|---|
| **Static analysis** | `fab-test bpa` checks each semantic model (Best Practice Analyzer). `fab-test pbir` checks each report (PBIR Inspector). | Either finds an error-level issue |
| **Publish and refresh** | Publishes every semantic model and report to a Fabric workspace, then refreshes each model | Publish or any refresh fails |
| **DAX tests** | `fab-test pql-test` runs each model's DAX tests against its published copy | Any test fails or cannot run |

Each job runs only if the one before it passed. Runs [go one at a time](#one-run-at-a-time), so each push is published and tested before the next one starts. The branch decides where the model goes and which tests run:

| Branch | Publishes to | DAX tests |
|---|---|---|
| `main` | `FABRIC_WORKSPACE_ID` | `<name>.PROD.Tests` and `<name>.ANY.Tests` |
| `dev`, or any other branch you run by hand | `FABRIC_DEV_WORKSPACE_ID` | `<name>.DEV.Tests` and `<name>.ANY.Tests` |

Every `fab-test` step sends its result to an Eventhouse and/or Lakehouse, including failed runs. `fab-test` is installed from PyPI as [`cft-fab-test`](https://pypi.org/project/cft-fab-test/).

## What you need

- An Azure DevOps project
- A Fabric workspace on a Fabric or Premium capacity, plus a second one if you use `dev`
- In that workspace (or any other): an **Eventhouse** with a KQL database, a **Lakehouse**, or both
- A **service principal** (Entra app registration with a client secret)

## Setup

### 1. Grant the service principal access

| Where | Grant |
|---|---|
| Fabric admin portal > Tenant settings | Enable *Service principals can use Fabric APIs* for the service principal (or a security group containing it) |
| Each workspace that receives the model and report | **Member** or **Contributor** |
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
| `FABRIC_WORKSPACE_ID` | GUID of the workspace `main` publishes to (from its URL: `/groups/<guid>/`) | Optional |
| `FABRIC_DEV_WORKSPACE_ID` | GUID of the workspace `dev` publishes to. Use a different workspace, or `dev` overwrites what `main` published. Needed only if you use `dev`. | Optional |
| `EVENTHOUSE_URI` | KQL database **Query URI**, `https://<cluster>.kusto.fabric.microsoft.com` | No |
| `EVENTHOUSE_DATABASE` | KQL database name | No |
| `LAKEHOUSE_WORKSPACE` | Lakehouse's workspace name or GUID | No |
| `LAKEHOUSE_NAME` | Lakehouse name or GUID | No |

Leave out the Eventhouse pair or the Lakehouse pair to send telemetry to just one destination. Each pair turns its destination on; there is no other switch.

### 4. Create the environment and its lock

The lock makes runs take turns. Both `dev` and `main` use this one environment. It is set in Azure DevOps, not in YAML.

1. In **Pipelines > Environments**, select **New environment**. Name it exactly `fab-test-dev`, and choose **None** for the resource.
2. Open the environment, then its **Approvals and checks** tab.
3. Add the **Exclusive lock** check. Set its timeout longer than you expect a run to wait in the queue: a run that waits past the timeout does not execute.

### 5. Create the pipeline

1. **Pipelines > New pipeline > Azure Repos Git**, pick the repository, then **Existing Azure Pipelines YAML file** and choose `/azure-pipelines.yml`.
2. Select **Run**.
3. On the first run, select **Permit** when the run asks for access to the `fab-test-telemetry` variable group or the `fab-test-dev` environment.

The pipeline runs on a Microsoft-hosted Windows agent because the BPA and PBIR Inspector tools ship as Windows binaries. If the run reports *No hosted parallelism has been purchased or granted*, request the free grant at <https://aka.ms/azpipelines-parallelism-request>.

The first run publishes `SampleModel` (semantic model and report) to the branch's workspace. Every later run updates them in place.

## Run it: change the model and the report

1. Open `sample/SampleModel.pbip` in Power BI Desktop.
2. Change the **semantic model**. For example, select the `Current Date Time` measure in `_Measures` and edit its description.
3. Change the **report**. For example, edit a visual's title.
4. Save, then commit and push to `dev` or `main`:

   ```powershell
   git add sample
   git commit -m "Update model and report"
   git push
   ```

The push starts the pipeline. Open the run to watch the three jobs. The **List ... tests** steps print every test, passed and failed. The analysis and test jobs publish their result files as pipeline artifacts: `static-analysis` and `dax-tests`.

You can also edit the files under `sample/` directly in Azure Repos. A push to `dev` or `main` starts a run only if it changes a file in a `*.SemanticModel` or `*.Report` folder under `sample/`. Other files, such as a `.pbip` file or this README, do not start one. **Run pipeline** starts a run at any time.

The trigger decides when a run starts, not what it covers: every run tests and publishes all the models and reports in `sample/`, not only the changed ones.

### One run at a time

Every run on a branch publishes to the same workspace, so two runs at once could test each other's models. The pipeline prevents this with three settings:

| Setting | Where | Effect |
|---|---|---|
| **Exclusive lock** check | `fab-test-dev` environment | Only one run at a time can enter the stage that uses the environment |
| `lockBehavior: sequential` | Stage in `azure-pipelines.yml` | Waiting runs stay queued and each one executes. The default, `runLatest`, cancels all but the newest. |
| One stage for all three jobs | `azure-pipelines.yml` | The lock is held from static analysis through the DAX tests. It is released when the stage ends, so separate stages would let another run publish before the tests finish. |

To check it, start two runs close together. The second waits at the stage until the first finishes, whether the first passes or fails. Runs on `dev` and `main` also wait for each other, because they share the environment.

Azure DevOps starts one run per **push**, not per commit. If you push three commits together, one run tests the last of them. Push commits separately to test each one.

### See a failure

Open `sample/SampleModel.SemanticModel/definition/functions.tmdl`, find `"MarvelFact should have more than 100 rows"` in `function 'DataQuality.ANY.Tests'`, and change the `100,` on the next line to `100000,`. (Edit this file, not the `.dax` copy: the pipeline runs the test functions saved in the model.) Commit and push. Static analysis and publish pass, and **DAX tests** fails. The failure is still recorded in telemetry with `status` `failed`. Change it back to fix the run.

An error-level BPA or PBIR finding stops the run at the **Static analysis** job, so nothing is published.

## Add another semantic model

Save the new PBIP project in `sample/` or a subfolder of it, then commit and push to `dev` or `main`. The pipeline finds every model and report there, so you don't edit `azure-pipelines.yml` or `deploy.py`. For each new model:

- **Keep the folder name and display name the same.** A model whose `.platform` file says `"displayName": "Sales"` must be in a folder named `Sales.SemanticModel`. Publishing stops with an error if they differ.
- **Give it access to its data.** If the source needs credentials, the first refresh fails until you set them on the published model in Fabric. Set them, then rerun the failed jobs.
- **Add DAX tests.** Install the [PQL.Assert](https://daxlib.org/package/PQL.Assert/) functions in the model and save at least one test function in it, named `<name>.DEV.Tests` (runs on `dev`), `<name>.PROD.Tests` (runs on `main`) or `<name>.ANY.Tests` (runs on both). In Power BI Desktop's DAX query view, define the function, then select **Update model with changes**. A `.dax` file in `DAXQueries` does not run unless the model has a function with the same name; the run fails if it is missing. A model with no tests for the branch is still published and refreshed, but the run finishes with a warning that it was not tested.

Models are refreshed one after another. If one refresh fails, the others still run, and then the job fails and names each model that failed.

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
| [azure-pipelines.yml](azure-pipelines.yml) | The three jobs, in one stage that runs take turns to enter. It maps Azure DevOps build variables onto the names `fab-test` reads for each record's repository, branch, commit, run and actor, and sets `AZURE_DEVOPS=true` so `origin` is `azure-devops`. |
| [requirements.txt](requirements.txt) | `cft-fab-test` with its Eventhouse and Lakehouse extras, pinned exactly because it is a pre-release |
| [fab-test.yml](fab-test.yml) | `fab-test` settings. `artifact_dir: sample` points it at the sample project. |
| [deployment/deploy.py](deployment/deploy.py) | Publishes every model and report in `sample/` with [`fabric-cicd`](https://pypi.org/project/fabric-cicd/), then refreshes each model through the Power BI REST API and waits for it to finish |
| [deployment/test_models.ps1](deployment/test_models.ps1) | Runs each model's DAX tests for the branch, then its `ANY` tests, and fails if any test fails or cannot run |
| [scripts/show_results.py](scripts/show_results.py) | Prints every BPA, PBIR Inspector and DAX test to the log. `fab-test` itself prints only counts. |
| [sample/](sample/) | A PBIP project: semantic model in TMDL, report in PBIR, DAX test functions in `SampleModel.SemanticModel/definition/functions.tmdl`, with query copies in `DAXQueries/*.Tests.dax` |

`fab-test` matches the environment in a test's name exactly, so the DAX test job runs it twice: once with `DEV` or `PROD`, and once with `ANY`. To test your own project, replace the contents of `sample/`.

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
