"""
# rapidpro_api_tools.py
This script acts as a CLI for various RapidPro API operations.
Currently supported operations:
    - count_flow_runs: Calculates run statistics for specific flows defined in .env
    - process_deletion_requests: Deletes messages, runs, and contacts for users in a specific group.
    - export_contacts: Exports contact data to CSV with allowlisted fields and group memberships.
    - upload_contacts_to_group: Adds contacts listed in a CSV to a group, creating the group if needed.
    - export_flow_runs: Downloads every flow run, and the results saved in them, to CSV.

Usage:
    python -m parenttext.rapidpro_api_tools --steps count_flow_runs
    python -m parenttext.rapidpro_api_tools --steps process_deletion_requests --dry-run
    python -m parenttext.rapidpro_api_tools --steps export_contacts
    python -m parenttext.rapidpro_api_tools --steps upload_contacts_to_group
    python -m parenttext.rapidpro_api_tools --steps export_flow_runs
"""

import argparse
import csv
import os
import requests
import time
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv
from os import getenv
import json

env = {}


def safe_getenv(key, default):
    if key not in env.keys():
        env[key] = getenv(key)

    if env[key] is None:
        env[key] = default

    return env[key]


def get_headers():
    token = env.get("RAPIDPRO_API_TOKEN")
    if not token:
        raise ValueError("RAPIDPRO_API_TOKEN is missing from environment variables.")
    return {
        "Authorization": f"Token {token}",
        "Content-Type": "application/json"
    }


def get_all_results(endpoint, host, params=None):
    """
    Generator to handle RapidPro API pagination automatically.
    """
    url = f"{host}/api/v2/{endpoint}"
    headers = get_headers()
    verify_ssl = safe_getenv("VERIFY_SSL", "true").lower() == "true"

    while url:
        try:
            response = requests.get(url, headers=headers, params=params, verify=verify_ssl)
            response.raise_for_status()
            data = response.json()
            
            for result in data.get("results", []):
                yield result
                
            url = data.get("next")
            # Clear params after first request so they aren't duplicated in next_url
            params = None 
        except requests.exceptions.RequestException as e:
            print(f"  [!] Error fetching {endpoint}: {e}")
            break


def chunked_action(endpoint, host, payload_key, item_list, action, extra_data=None):
    """
    Helper to perform bulk actions in chunks.
    """
    if not item_list:
        return

    # Default batch size for RapidPro is usually 100
    BATCH_SIZE = 100
    headers = get_headers()
    url = f"{host}/api/v2/{endpoint}"
    verify_ssl = safe_getenv("VERIFY_SSL", "true").lower() == "true"
    
    print(f"  > Prepared {action} for {len(item_list)} items via {endpoint}...")

    if env.get("dry_run"):
        print(f"    [DRY RUN] Would execute POST to {endpoint} with {len(item_list)} items.")
        return

    for i in range(0, len(item_list), BATCH_SIZE):
        batch = item_list[i:i + BATCH_SIZE]
        payload = {
            "action": action,
            payload_key: batch
        }
        if extra_data:
            payload.update(extra_data)
            
        try:
            response = requests.post(url, headers=headers, json=payload, verify=verify_ssl)
            if response.status_code in [200, 204]:
                print(f"    ✔ Processed batch {i // BATCH_SIZE + 1} ({len(batch)} items)")
            else:
                print(f"    [!] Failed batch {i // BATCH_SIZE + 1}: {response.status_code} - {response.text}")
        except requests.exceptions.RequestException as e:
            print(f"    [!] Request error: {e}")


def get_all_flows_mapping(host):
    """
    Fetches all flows from the API to build a dictionary mapping:
    {'Flow Name': 'Flow UUID'}
    """
    print(f"  > Fetching flow definitions from {host}...")
    flow_mapping = {}
    
    for flow in get_all_results("flows.json", host):
        flow_mapping[flow["name"]] = flow["uuid"]
            
    return flow_mapping


def get_run_stats_for_uuid(host, flow_uuid, flow_name):
    """
    Fetches all runs for a specific flow UUID and counts totals.
    """
    print(f"  > Processing runs for: {flow_name}...")
    
    total_runs = 0
    responded_true_count = 0
    response_values = {"None": 0}
    
    params = {"flow": flow_uuid}
    
    for run in get_all_results("runs.json", host, params=params):
        total_runs += 1
        if run.get("responded") is True:
            responded_true_count += 1
            # Summarize values:
            values = {v["name"]: v["value"] for v in run["values"].values()}
            values = str(dict(sorted(values.items())))
            if values not in response_values.keys():
                response_values[values] = 1
            else:
                response_values[values] += 1
        else:
            response_values["None"] += 1
            
    response_values = dict(sorted(response_values.items()))
    return total_runs, responded_true_count, response_values


def step_count_flow_runs():
    host = getenv("RAPIDPRO_URL")
    target_names_str = safe_getenv("FLOW_NAMES", "")
    target_names = [name.strip() for name in target_names_str.split(",") if name.strip()]

    if not target_names:
        print("  [!] No flow names found in FLOW_NAMES environment variable.")
        return

    # 1. Map Names to UUIDs
    all_flows = get_all_flows_mapping(host)
    results = []

    # 2. Iterate and Count
    for name in target_names:
        uuid = all_flows.get(name)
        
        if uuid:
            total, responded, response_values = get_run_stats_for_uuid(host, uuid, name)
            results.append({
                "Flow Name": name,
                "Flow UUID": uuid,
                "Total Runs": total,
                "Responded True": responded,
                "Responded %": f"{(responded/total*100):.1f}%" if total > 0 else "0%",
                "Response Values": response_values,
            })
        else:
            print(f"  [!] Warning: Could not find UUID for flow named '{name}'")
            results.append({
                "Flow Name": name,
                "Flow UUID": "NOT FOUND",
                "Total Runs": 0,
                "Responded True": 0,
                "Responded %": "N/A",
                "Response Values": "N/A",
            })

    # 3. Output to CSV
    output_filename = safe_getenv("OUTPUT_FILE", "flow_run_stats.csv")

    if ".csv" in output_filename:
        keys = ["Flow Name", "Flow UUID", "Total Runs", "Responded True", "Responded %", "Response Values"]
        
        try:
            with open(output_filename, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=keys)
                writer.writeheader()
                writer.writerows([{k: r.get(k) for k in keys} for r in results])
            print(f"  > Results written to {output_filename}")
        except IOError as e:
            print(f"  [!] Error writing output file: {e}")
    elif "report" in output_filename:
        output = ""

        output += "## Successful Response Quadrant Chart\n"

        success_lambda = lambda item: sum([item["Response Values"][k] for k in item["Response Values"].keys() if "yes" in k or "new" in k or "complete" in k])
        results = [r | {"Successes": success_lambda(r)} for r in results]
        output += f"```mermaid\n{generate_quadrant_chart(results, 'Successes')}\n```\n"
        output += "## Total Response Quadrant Chart\n"
        output += f"```mermaid\n{generate_quadrant_chart(results, 'Responded True')}\n```\n"


        output += f"""\n## Response Type Pie Charts"""
        for pie in generate_pie_charts(results):
            output += f"\n```mermaid\n{pie}\n```"

        output += "\n## Results Table\n"
        L = results
        output+=f"|{'|'.join(L[0])}|\n|{'|'.join('-'*len(k)for k in L[0])}|\n"+''.join(f"|{'|'.join(map(str,d.values()))}|\n"for d in L)
            
        output += f"\n<details>\n<summary>Raw Data</summary>\n\n```\n{results}\n```\n</details>\n"
        try:
            with open(output_filename, "w", newline="", encoding="utf-8") as f:
                f.write(output)
            print(f"  > Results written to {output_filename}")
        except IOError as e:
            print(f"  [!] Error writing output file: {e}")


def step_process_deletion_requests():
    host = getenv("RAPIDPRO_URL")
    target_group_name = safe_getenv("DELETION_REQUEST_GROUP", "deletion request")

    print(f"  > Looking for group '{target_group_name}'...")
    
    # 1. Find the Group UUID
    target_group_uuid = None
    for group in get_all_results("groups.json", host, {"name": target_group_name}):
        if group["name"] == target_group_name:
            target_group_uuid = group["uuid"]
            break
    
    if not target_group_uuid:
        print(f"  [!] Group '{target_group_name}' not found. Aborting.")
        return

    print(f"  > Found Group UUID: {target_group_uuid}")

    # 2. Get Contacts in the group
    print("  > Fetching contacts in group...")
    contacts = list(get_all_results("contacts.json", host, {"group": target_group_uuid}))
    print(f"  > Found {len(contacts)} contacts.")

    if not contacts:
        return

    # Print start info
    print("\n  --- Contacts Queued for Deletion ---")
    print(f"  {'Contact UUID':<40} | {'Created On'}")
    print("  " + "-" * 80)
    for contact in contacts:
        print(f"  {contact['uuid']:<40} | {contact['created_on']}")
    print("  " + "-" * 80 + "\n")

    if env.get("dry_run"):
        print("  [DRY RUN] Skipping artifact collection and deletion steps.")
        return

    all_message_ids = []
    all_run_uuids = []
    contacts_to_delete = []
    deletion_log = []

    # 3. Collect Artifacts (Messages and Runs)
    print("  > Collecting artifacts (Messages/Runs)...")
    for i, contact in enumerate(contacts):
        c_uuid = contact["uuid"]
        c_created = contact["created_on"]
        
        # Get Messages
        msg_count = 0
        for m in get_all_results("messages.json", host, {"contact": c_uuid}):
            all_message_ids.append(m["id"])
            msg_count += 1
            
        # Get Runs
        run_count = 0
        for r in get_all_results("runs.json", host, {"contact": c_uuid}):
            all_run_uuids.append(r["uuid"])
            run_count += 1

        contacts_to_delete.append(c_uuid)
        
        # Prepare log entry
        deletion_log.append({
            "uuid": c_uuid,
            "created_on": c_created,
            "deleted_at": None,
            "status": "PENDING"
        })
        
        if (i + 1) % 10 == 0:
            print(f"    Processed {i + 1}/{len(contacts)} contacts...")

    print(f"  > Artifacts collected: {len(all_message_ids)} messages, {len(all_run_uuids)} runs.")

    # 4. Delete Messages
    failed_msgs = []
    if all_message_ids:
        print(f"  > Deleting {len(all_message_ids)} messages...")
        failed_msgs = chunked_action("message_actions.json", host, "messages", all_message_ids, "delete")
    else:
        print("  > No messages to delete.")

    # 5. Delete Runs
    failed_runs = []
    if all_run_uuids:
        print(f"  > Deleting {len(all_run_uuids)} runs...")
        failed_runs = chunked_action("run_actions.json", host, "runs", all_run_uuids, "delete")
    else:
        print("  > No runs to delete.")

    # --- VERIFICATION STEP ---
    # If any messages or runs failed to delete, we STOP here.
    # This prevents deleting the contact if their data (PII) is still stuck in the system.
    if failed_msgs or failed_runs:
        print("\n  [!] SAFETY STOP: Artifact deletion failed.")
        print(f"      - {len(failed_msgs)} messages failed to delete.")
        print(f"      - {len(failed_runs)} runs failed to delete.")
        print("      Contacts will NOT be deleted to prevent residual orphaned data.")
        print("      Please inspect the logs/errors and re-run.")
        return 

    # 6. Delete Contacts (Only proceeds if above check passed)
    if contacts_to_delete:
        print(f"  > Deleting {len(contacts_to_delete)} contacts...")
        chunked_action("contact_actions.json", host, "contacts", contacts_to_delete, "delete")
        now = datetime.now().isoformat()
        for log in deletion_log:
            log["deleted_at"] = now
    else:
        print("  > No contacts to delete.")

    # 7. Final Table
    print("\n" + "="*90)
    print("DELETION SUMMARY")
    print("="*90)
    print(f"{'Contact UUID':<38} | {'Deleted At'}")
    print("-" * 90)
    for entry in deletion_log:
        deleted_at = entry["deleted_at"] or "N/A"
        print(f"{entry['uuid']:<38} | {deleted_at}")
    print("="*90)


def step_export_contacts(host=None, output_filename=None, allowlist_fields=None, denylist_fields=None):
    if host is None: host = getenv("RAPIDPRO_URL")
    if output_filename is None: output_filename = safe_getenv("OUTPUT_FILE", "contacts.csv")
    if allowlist_fields is None:
        allowlist_str = safe_getenv("ALLOWLIST_FIELDS", "")
        allowlist_fields = [f.strip() for f in allowlist_str.split(",") if f.strip()]
        if allowlist_fields == []:
            allowlist_fields = [f["key"] for f in get_all_results("fields.json", host)]
    if denylist_fields is None: 
        denylist_str = safe_getenv("DENYLIST_FIELDS", "")
        denylist_fields = [f.strip() for f in denylist_str.split(",") if f.strip()]
    allowlist_fields = ["_".join(f.split(" ")).lower() for f in allowlist_fields]
    denylist_fields = ["_".join(f.split(" ")).lower() for f in denylist_fields]

    fields_to_get = sorted(list(set(allowlist_fields)-set(denylist_fields)))

    print("  > Exporting contact data...")
    print(f"  > Fields to get: {fields_to_get}")

    # 1. Fetch Groups to create boolean columns
    print("  > Fetching group definitions...")
    groups_mapping = {}  # UUID -> Name
    for group in get_all_results("groups.json", host):
        groups_mapping[group["uuid"]] = group["name"]
    
    sorted_group_names = sorted(groups_mapping.values())
    print(f"  > Found {len(sorted_group_names)} groups for schema.")

    # 2. Prepare CSV Header
    # Base fields + allowlisted fields + group booleans
    header = ["uuid", "created_on"] + fields_to_get + sorted_group_names

    # 3. Fetch Contacts and Write to CSV
    print(f"  > Fetching contacts and writing to {output_filename}...")
    try:
        with open(output_filename, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=header, extrasaction='ignore')
            writer.writeheader()

            count = 0
            for contact in get_all_results("contacts.json", host):
                row = {
                    "uuid": contact.get("uuid"),
                    "created_on": contact.get("created_on"),
                }

                # Add Allowlisted Fields
                fields = contact.get("fields", {})
                for field in fields_to_get:
                    row[field] = fields.get(field, "")

                # Add Group Memberships
                contact_group_uuids = set([g['uuid'] for g in contact.get("groups", []) if 'uuid' in g.keys()]) # Set of UUIDs
                for g_uuid, g_name in groups_mapping.items():
                    row[g_name] = g_uuid in contact_group_uuids

                filter_true = (
                    row["consent"] == "yes"
                    or 
                    safe_getenv("IGNORE_CONSENT_COLUMN", "FALSE").lower() == "true"
                    )
                if filter_true:
                    writer.writerow(row)
                    count += 1
                if count % 1000 == 0:
                    print(f"    Exported {count} contacts...")

            print(f"  > Finished exporting {count} contacts to {output_filename}.")

    except IOError as e:
        print(f"  [!] Error writing output file: {e}")


def step_upload_contacts_to_group():
    host = getenv("RAPIDPRO_URL")
    # Default to "upload_contacts.csv" if not specified
    input_filename = safe_getenv("UPLOAD_FILE", "upload_contacts.csv")
    target_group_name = getenv("UPLOAD_GROUP_NAME")

    if not target_group_name:
        print("  [!] Group name not specified. Please set UPLOAD_GROUP_NAME in your environment.")
        return

    if not os.path.exists(input_filename):
        print(f"  [!] Input file '{input_filename}' not found.")
        return

    print(f"  > Reading contacts from {input_filename}...")
    contacts = []
    urns = []
    try:
        with open(input_filename, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            # Normalize headers to lowercase to handle casing differences
            headers = [h.strip().lower() for h in reader.fieldnames] if reader.fieldnames else []
            reader.fieldnames = headers
            
            for row in reader:
                if "uuid" in row and row["uuid"].strip():
                    contacts.append(row["uuid"].strip())
                elif "urn" in row and row["urn"].strip():
                    urns.append(row["urn"].strip())
                elif "urns" in row and row["urns"].strip():
                    urns.append(row["urns"].strip())
    except IOError as e:
        print(f"  [!] Error reading input file: {e}")
        return

    if contacts:
        payload_key = "contacts"
        items = contacts
    elif urns:
        payload_key = "urns"
        items = urns
    else:
        print("  [!] No contacts found. The CSV must have a 'uuid' or 'urn' column.")
        return

    print(f"  > Found {len(items)} contacts to add.")

    print(f"  > Checking if group '{target_group_name}' exists...")
    target_group_uuid = None
    for group in get_all_results("groups.json", host, {"name": target_group_name}):
        if group["name"] == target_group_name:
            target_group_uuid = group["uuid"]
            break

    headers = get_headers()
    verify_ssl = safe_getenv("VERIFY_SSL", "true").lower() == "true"

    if not target_group_uuid:
        print(f"  > Group not found. Creating new group '{target_group_name}'...")
        if not env.get("dry_run"):
            try:
                response = requests.post(
                    f"{host}/api/v2/groups.json",
                    headers=headers,
                    json={"name": target_group_name},
                    verify=verify_ssl
                )
                response.raise_for_status()
                target_group_uuid = response.json()["uuid"]
                print(f"  > Created group UUID: {target_group_uuid}")
            except requests.exceptions.RequestException as e:
                print(f"  [!] Failed to create group: {e}")
                return
        else:
            print(f"  [DRY RUN] Would create group '{target_group_name}'.")
            target_group_uuid = "DRY-RUN-UUID"
    else:
        print(f"  > Found existing group UUID: {target_group_uuid}")

    print(f"  > Adding {len(items)} contacts to group '{target_group_name}' in batches...")
    chunked_action("contact_actions.json", host, payload_key, items, "add", {"group": target_group_uuid})
    print("  > Done adding contacts.")


def generate_quadrant_chart(data, response_key):
    # 1. Filter out empty runs and calculate Max for Normalization
    valid_data = [d for d in data if d['Total Runs'] > 0]
    max_runs = max(d['Total Runs'] for d in valid_data) if valid_data else 1

    # 2. Start the Mermaid String
    chart = [
        "quadrantChart",
        '    title "Strategy Analysis: Volume vs. Engagement"',
        '    x-axis "Low Volume" --> "High Volume"',
        '    y-axis "Low Response" --> "High Response"',
        '    quadrant-1 "High Impact"',     # Top Right (Mermaid treats Q1 as Top Right)
        '    quadrant-2 "Niche Success"',       # Top Left (Mermaid treats Q2 as Top Left)
        '    quadrant-3 "Low Priority"',        # Bottom Left
        '    quadrant-4 "Missed Opportunity"'   # Bottom Right
    ]

    # 3. Process each item
    for item in valid_data:
        # CLEAN NAME: Remove prefix, title case, and truncate if too long
        raw_name = item['Flow Name'].replace('interaction - ', '').replace('_', ' ').title()
        if len(raw_name) > 15:
            clean_name = raw_name[:12] + ".."
        else:
            clean_name = raw_name
        
        # NORMALIZE X (Volume): 0.0 to 1.0
        # We start X at 0.02 to ensure points aren't squashed against the very edge
        x_val = item['Total Runs'] / max_runs
        if x_val < 0.02: x_val = 0.02
        if x_val > 0.99: x_val = 0.99
        
        # NORMALIZE Y (Response %): 0.0 to 1.0
        y_val = float(item[response_key]) / item['Total Runs']
        if y_val < 0.02: y_val = 0.02
        if y_val > 0.99: y_val = 0.99
        
        # Append formatted line
        chart.append(f'    "{raw_name}": [{x_val:.2f}, {y_val:.2f}]')

    return "\n".join(chart)


def generate_pie_charts(data):
    all_charts = []
    
    for item in data:
        # Skip flows with no runs
        if item['Total Runs'] == 0:
            continue
            
        flow_name = item['Flow Name'].replace('interaction - ', '').replace('_', ' ').title()
        
        # Start Mermaid Pie Block
        chart_code = [f'pie title "{flow_name}"']
        
        # Sort values so largest slices are first (better visual)
        sorted_responses = sorted(item['Response Values'].items(), key=lambda x: x[1], reverse=True)
        
        for key, count in sorted_responses:
            if count > 0:
                label = key.replace('"', "'") # Avoid quote syntax errors
                chart_code.append(f'    "{label}" : {count}')
        
        all_charts.append("\n".join(chart_code))

    return all_charts


FLOW_RUN_FIELDS = [
    "run_uuid", "flow_uuid", "flow_name", "contact_uuid", "start_uuid", "responded",
    "created_on", "modified_on", "exited_on", "exit_type",
]
FLOW_RUN_RESULT_FIELDS = [
    "run_uuid", "flow_name", "contact_uuid", "key", "name", "value", "category",
    "node_uuid", "time",
]
MAX_FETCH_ATTEMPTS = 8


class FlowRunExportError(Exception):
    pass


def normalise_field_key(name):
    return "_".join(name.split()).lower()


def flow_run_row(run):
    return {
        "run_uuid": run["uuid"],
        "flow_uuid": run["flow"]["uuid"],
        "flow_name": run["flow"]["name"],
        "contact_uuid": run["contact"]["uuid"],
        "start_uuid": (run.get("start") or {}).get("uuid"),
        "responded": run["responded"],
        "created_on": run["created_on"],
        "modified_on": run["modified_on"],
        "exited_on": run["exited_on"],
        "exit_type": run["exit_type"],
    }


def flow_run_result_rows(run, private_flows):
    if run["flow"]["uuid"] in private_flows:
        return
    for key, result in (run.get("values") or {}).items():
        yield {
            "run_uuid": run["uuid"],
            "flow_name": run["flow"]["name"],
            "contact_uuid": run["contact"]["uuid"],
            "key": key,
            "name": result.get("name"),
            "value": result.get("value"),
            "category": result.get("category"),
            "node_uuid": result.get("node"),
            "time": result.get("time"),
        }


def fetch_page(session, url):
    """
    Get one page, waiting out rate limits and retrying temporary failures.
    Unlike get_all_results, this raises rather than stopping early, so an
    export is never silently cut short.
    """
    for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
        wait = min(2**attempt, 60)
        try:
            response = session.get(url, timeout=120)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "")
                wait = int(retry_after) + 1 if retry_after.isdigit() else 60
                problem = "rate limited"
            elif response.status_code >= 500:
                problem = f"server error {response.status_code}"
            else:
                response.raise_for_status()
                return response.json()
        except (requests.ConnectionError, requests.Timeout, ValueError) as e:
            problem = type(e).__name__
        if attempt < MAX_FETCH_ATTEMPTS:
            print(f"    {problem}, retrying in {wait}s", flush=True)
            time.sleep(wait)
    raise FlowRunExportError(f"Gave up after {MAX_FETCH_ATTEMPTS} attempts ({problem})")


def find_private_flows(session, host, denylist):
    """
    Return {uuid: name} of flows that save a result to a denylisted contact field.

    Survey answers are often stored under generic result keys such as "variable",
    so the result key alone does not show that an answer is private.
    """
    if not denylist:
        return {}
    uuids = []
    url = f"{host}/api/v2/flows.json"
    while url:
        page = fetch_page(session, url)
        uuids += [flow["uuid"] for flow in page["results"]]
        url = page["next"]

    private = {}
    for i in range(0, len(uuids), 20):
        query = {"flow": uuids[i:i + 20], "dependencies": "none"}
        url = requests.Request("GET", f"{host}/api/v2/definitions.json", params=query).prepare().url
        for flow in fetch_page(session, url)["flows"]:
            for node in flow["nodes"]:
                for action in node.get("actions", []):
                    if (
                        action["type"] == "set_contact_field"
                        and action["field"]["key"] in denylist
                        and "results" in action.get("value", "")
                    ):
                        private[flow["uuid"]] = flow["name"]
    return private


def save_export_progress(path, progress):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(progress, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def load_or_start_export(output_dir, host, after):
    """Return saved progress, or create empty CSVs and new progress."""
    progress_path = output_dir / "progress.json"
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if (progress["host"], progress["after"]) != (host, after):
            raise FlowRunExportError(
                f"{output_dir} holds an export with different settings. Use another FLOW_RUNS_OUTPUT_DIR."
            )
        if progress["next"] is None:
            raise FlowRunExportError(
                f"{output_dir} already holds a finished export. Use another FLOW_RUNS_OUTPUT_DIR."
            )
        print(f"  > Resuming after {progress['runs']:,} runs")
        return progress

    files = {"flow_runs.csv": FLOW_RUN_FIELDS, "flow_run_results.csv": FLOW_RUN_RESULT_FIELDS}
    for name in files:
        if (output_dir / name).exists():
            raise FlowRunExportError(f"{output_dir / name} already exists. Use another FLOW_RUNS_OUTPUT_DIR.")
    output_dir.mkdir(parents=True, exist_ok=True)
    sizes = {}
    for name, fields in files.items():
        with open(output_dir / name, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(fields)
        sizes[name] = os.path.getsize(output_dir / name)

    query = {"paths": "false"}
    if after:
        query["after"] = after
    first_url = requests.Request("GET", f"{host}/api/v2/runs.json", params=query).prepare().url
    progress = {
        "host": host,
        "after": after,
        "started_on": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "next": first_url,
        "runs": 0,
        "results": 0,
        "sizes": sizes,
    }
    save_export_progress(progress_path, progress)
    return progress


def export_flow_runs(session, host, output_dir, after, private_flows, max_pages=None):
    """Write runs page by page, saving progress after each so a rerun resumes."""
    progress = load_or_start_export(output_dir, host, after)
    run_path = output_dir / "flow_runs.csv"
    result_path = output_dir / "flow_run_results.csv"

    # Drop anything written after the last saved page, so resuming adds no duplicates.
    for path in (run_path, result_path):
        if path.stat().st_size < progress["sizes"][path.name]:
            raise FlowRunExportError(f"{path} is shorter than expected, so this export cannot be resumed.")
        os.truncate(path, progress["sizes"][path.name])

    pages = 0
    with open(run_path, "a", newline="", encoding="utf-8") as run_file, \
            open(result_path, "a", newline="", encoding="utf-8") as result_file:
        run_writer = csv.DictWriter(run_file, FLOW_RUN_FIELDS)
        result_writer = csv.DictWriter(result_file, FLOW_RUN_RESULT_FIELDS)
        while progress["next"] and (max_pages is None or pages < max_pages):
            page = fetch_page(session, progress["next"])
            for run in page["results"]:
                run_writer.writerow(flow_run_row(run))
                progress["runs"] += 1
                for row in flow_run_result_rows(run, private_flows):
                    result_writer.writerow(row)
                    progress["results"] += 1
            run_file.flush()
            result_file.flush()
            progress["sizes"] = {p.name: p.stat().st_size for p in (run_path, result_path)}
            progress["next"] = page["next"]
            save_export_progress(output_dir / "progress.json", progress)
            pages += 1
            if pages % 20 == 0 and page["results"]:
                print(f"    {progress['runs']:,} runs, back to {page['results'][-1]['modified_on'][:10]}", flush=True)
    return progress


def step_export_flow_runs():
    host = getenv("RAPIDPRO_URL").rstrip("/")
    output_dir = Path(safe_getenv("FLOW_RUNS_OUTPUT_DIR", "flow_runs"))
    after = safe_getenv("FLOW_RUNS_AFTER", "") or None
    denylist = {normalise_field_key(f) for f in safe_getenv("DENYLIST_FIELDS", "").split(",") if f.strip()}
    verify_ssl = safe_getenv("VERIFY_SSL", "true").lower() == "true"

    session = requests.Session()
    session.headers["Authorization"] = f"Token {env['RAPIDPRO_API_TOKEN']}"
    session.verify = verify_ssl
    try:
        private_flows = find_private_flows(session, host, denylist)
        for name in sorted(private_flows.values()):
            print(f"  > Leaving out results from: {name}")
        progress = export_flow_runs(session, host, output_dir, after, private_flows)
    except (KeyboardInterrupt, FlowRunExportError, requests.RequestException) as e:
        raise SystemExit(
            f"  [!] Stopped: {e or 'interrupted'}. Run the same command again to resume."
        )

    print(f"  > {progress['runs']:,} runs and {progress['results']:,} results in {output_dir}")
    print("  > Runs that changed during the download may be missing or out of date.")
    print(f"    To fetch those, set FLOW_RUNS_AFTER={progress['started_on']} and a new FLOW_RUNS_OUTPUT_DIR.")


step_dict = {
    "count_flow_runs": {
        "fn": step_count_flow_runs,
        "start_msg": "Starting flow run analysis",
        "end_msg": "Flow run analysis complete",
        "required_env": [
            "RAPIDPRO_API_TOKEN",
            "RAPIDPRO_URL",
            "FLOW_NAMES"
        ],
    },
    "process_deletion_requests": {
        "fn": step_process_deletion_requests,
        "start_msg": "Starting deletion request processing",
        "end_msg": "Deletion processing complete",
        "required_env": [
            "RAPIDPRO_API_TOKEN",
            "RAPIDPRO_URL",
        ],
    },
    "export_contacts": {
        "fn": step_export_contacts,
        "start_msg": "Starting contact export",
        "end_msg": "Contact export complete",
        "required_env": [
            "RAPIDPRO_API_TOKEN",
            "RAPIDPRO_URL",
        ]
    },
    "upload_contacts_to_group": {
        "fn": step_upload_contacts_to_group,
        "start_msg": "Starting contact upload to group",
        "end_msg": "Contact upload complete",
        "required_env": [
            "RAPIDPRO_API_TOKEN",
            "RAPIDPRO_URL",
            "UPLOAD_GROUP_NAME"
        ]
    },
    "export_flow_runs": {
        "fn": step_export_flow_runs,
        "start_msg": "Starting flow run export",
        "end_msg": "Flow run export complete",
        "required_env": [
            "RAPIDPRO_API_TOKEN",
            "RAPIDPRO_URL",
        ]
    },
}


def assert_env_exists(step_list):
    load_dotenv(".env")

    failure_list = []
    for step_name in step_list:
        step = step_dict.get(step_name)
        if not step:
            continue 
            
        try:
            for e in step.get("required_env", []):
                env[e] = getenv(e)
                if env[e] is None:
                    failure_list.append(e)
        except KeyError:
            continue

    if len(failure_list) != 0:
        raise Exception(
            f"Required environment variables not found: {failure_list}\n"
            "Maybe you need a .env file?"
        )


def main(step_list, dry_run: bool = False):
    env["dry_run"] = dry_run
    
    assert_env_exists(step_list)

    print("=" * 50)
    print("🚀 Starting RapidPro Tools Pipeline")
    if dry_run:
        print("   [DRY RUN ENABLED]")
    print("=" * 50)

    for i, step_name in enumerate(step_list):
        if step_name not in step_dict:
            print(f"⚠️  Step '{step_name}' not found. Skipping.")
            continue
            
        step = step_dict[step_name]
        print(f"\n🚀 Step {i+1}: {step['start_msg']}")
        step["fn"]()
        print(f"✅ Step {i+1}: {step['end_msg']}")

    print("\n" + "=" * 50)
    print("🎉 Execution finished!")
    print("=" * 50)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="A CLI tool for interacting with the RapidPro API."
    )

    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="Perform a dry run (skips destructive actions like deletes).",
    )

    parser.add_argument(
        "--steps",
        type=str,
        nargs="+",
        default=["count_flow_runs"],
        help=(
            "Space separated list of steps/tools to run.\n"
            f"Options: {[step_name for step_name in step_dict.keys()]}"
        ),
    )

    args = parser.parse_args()

    main(
        step_list=args.steps,
        dry_run=args.dry_run,
    )