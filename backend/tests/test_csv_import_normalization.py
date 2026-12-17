"""CSV import normalisation: missing-value markers never become identifiers."""
from __future__ import annotations

import json


# ---------------------------------------------------------------------------
# Evaluation cases import (/api/evaluation/import-cases)
# ---------------------------------------------------------------------------


def _import(client, csv_body: bytes):
    r = client.post(
        "/api/evaluation/import-cases",
        files={"file": ("cases.csv", csv_body, "text/csv")},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_blank_required_fields_rejected(client):
    csv_body = (
        "dataset_id,split,source_title,target_title,expert_label\n"
        ",development,A,B,equivalent\n"
        "csv-norm-1,,C,D,equivalent\n"
        "csv-norm-1,development,,E,equivalent\n"
        "csv-norm-1,development,F,G,\n"
    ).encode()
    data = _import(client, csv_body)
    assert data["imported"] == 0
    cols = [e["column"] for e in data["row_errors"]]
    assert cols[0] == "dataset_id"
    assert "split" in cols[1]
    assert cols[2] == "source/target_title"
    assert cols[3] == "expert_label"
    assert all(e["message"] == "required" for e in data["row_errors"] if e["column"] != "split")


def test_whitespace_only_identifiers_rejected(client):
    csv_body = (
        "dataset_id,split,source_title,target_title,expert_label\n"
        "   ,development,A,B,equivalent\n"
        "csv-norm-ws,development,   ,B,equivalent\n"
    ).encode()
    data = _import(client, csv_body)
    assert data["imported"] == 0
    assert data["row_errors"][0]["column"] == "dataset_id"
    assert data["row_errors"][1]["column"] == "source/target_title"


def test_nan_and_none_markers_never_stored_as_identifiers(client):
    # pandas parses literal "nan"/"None" cells as missing values; they must
    # surface as required-field errors or documented defaults — never as the
    # literal strings "nan"/"None".
    csv_body = (
        "dataset_id,dataset_version,group_key,split,source_title,target_title,expert_label\n"
        "nan,v1,gA,development,Alpha,Beta,equivalent\n"
        "csv-norm-nan,none,,development,Gamma,Delta,equivalent\n"
    ).encode()
    data = _import(client, csv_body)
    # row 2: dataset_id missing -> required error
    assert any(
        e["row"] == 2 and e["column"] == "dataset_id" for e in data["row_errors"]
    )
    cases = client.get("/api/evaluation/cases", params={"dataset_id": "csv-norm-nan"}).json()
    assert len(cases) == 1
    stored = cases[0]
    # version cell "none" -> missing -> documented default "v1" (never "none")
    assert stored["dataset_version"] == "v1"
    # blank group_key -> derived hash, never the literal "nan"/"None"/""
    assert stored["group_key"]
    assert stored["group_key"].lower() not in ("nan", "none")


def test_blank_group_keys_derive_distinct_groups(client):
    csv_body = (
        "dataset_id,group_key,split,source_title,target_title,expert_label\n"
        "csv-norm-gk,,development,Group Course One,Group Course Two,equivalent\n"
        "csv-norm-gk,,development,Other Course X,Other Course Y,equivalent\n"
    ).encode()
    data = _import(client, csv_body)
    assert data["imported"] == 2, data
    cases = client.get("/api/evaluation/cases", params={"dataset_id": "csv-norm-gk"}).json()
    groups = {c["group_key"] for c in cases}
    assert len(groups) == 2  # derived per-pair, never a shared "nan" bucket
    assert "nan" not in {g.lower() for g in groups}


def test_malformed_components_json_row_error_no_exception(client):
    csv_body = (
        "dataset_id,split,source_title,target_title,expert_label,components_json\n"
        "csv-norm-comp,development,A,B,equivalent,not-json{{\n"
        "csv-norm-comp,development,C,D,equivalent,\"[1,2]\"\n"
    ).encode()
    data = _import(client, csv_body)
    assert data["imported"] == 0
    assert len(data["row_errors"]) == 2
    assert all(e["column"] == "components_json" for e in data["row_errors"])
    assert all("invalid JSON" in e["message"] for e in data["row_errors"])


def test_valid_csv_still_imports(client):
    csv_body = (
        "dataset_id,dataset_version,split,source_title,target_title,"
        "source_description,target_description,expert_label,group_key\n"
        "csv-norm-valid,v3,development,Sys Prog,Systems Programming,"
        "os kernels,os scheduling,equivalent,g-valid-1\n"
        "csv-norm-valid,v3,heldout_test,Net Basics,Computer Networks,"
        "tcp ip,udp tcp,not_equivalent,g-valid-2\n"
        "csv-norm-valid,v3,validation,Db Design,Data Modelling,"
        "normalisation keys,normal forms,partial_bridge_needed,g-valid-3\n"
    ).encode()
    data = _import(client, csv_body)
    assert data == {"imported": 3, "row_errors": []}
    cases = client.get("/api/evaluation/cases", params={"dataset_id": "csv-norm-valid"}).json()
    assert {c["split"] for c in cases} == {"development", "heldout_test", "validation"}
    assert all(c["dataset_version"] == "v3" for c in cases)
    # components_json blank -> None, not "nan"
    assert all(c["components_json"] is None for c in cases)


# ---------------------------------------------------------------------------
# Academic records import (/api/records/import/csv)
# ---------------------------------------------------------------------------


def _records_import(client, csv_body: bytes):
    r = client.post(
        "/api/records/import/csv",
        files={"file": ("records.csv", csv_body, "text/csv")},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _make_case(client, code: str):
    r = client.post(
        "/api/students",
        json={
            "case_code": code,
            "name_or_alias": "CSV-NORM",
            "previous_institution": "InstA",
            "target_institution": "InstB",
            "programme": "B.Tech",
            # keep seeded-demo assertions in other suites intact
            "is_illustrative_demo": True,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_records_blank_required_fields_row_errors(client):
    _make_case(client, "CSV-NORM-1")
    csv_body = (
        "case_code,role,course_code,course_title,institution,credits,total_workload_hours\n"
        ",source,CS101,Data Structures,InstX,3,40\n"
        "CSV-NORM-1,assistant,CS102,Algorithms,InstX,3,40\n"
        "CSV-NORM-1,source,,Missing Code,InstX,3,40\n"
        "CSV-NORM-1,source,CS103,,InstX,3,40\n"
    ).encode()
    data = _records_import(client, csv_body)
    assert data["imported"] == 0
    cols = [(e["column"], e["message"]) for e in data["row_errors"]]
    assert cols[0] == ("case_code", "required")
    assert cols[1][0] == "role" and "source|target" in cols[1][1]
    assert cols[2] == ("course_*", "course_code/title/institution required")
    assert cols[3] == ("course_*", "course_code/title/institution required")


def test_records_numeric_validation_and_zero_preserved(client):
    _make_case(client, "CSV-NORM-2")
    base = "case_code,role,course_code,course_title,institution,credits,total_workload_hours\n"
    csv_body = (
        base
        # missing credits -> required
        + "CSV-NORM-2,source,CS201,No Credits,InstY,,40\n"
        # non-numeric credits -> must be numeric
        + "CSV-NORM-2,source,CS202,Bad Credits,InstY,abc,40\n"
        # negative credits -> > 0
        + "CSV-NORM-2,source,CS203,Neg Credits,InstY,-3,40\n"
        # negative workload -> >= 0
        + "CSV-NORM-2,source,CS204,Neg Workload,InstY,3,-10\n"
        # VALID: workload 0 must be preserved (numeric zero, schema ge=0)
        + "CSV-NORM-2,target,CS205,Zero Workload,InstY,3,0\n"
    ).encode()
    data = _records_import(client, csv_body)
    assert data["imported"] == 1, data
    msgs = [(e["column"], e["message"]) for e in data["row_errors"]]
    assert ("credits", "required") in msgs
    assert ("credits", "must be numeric") in msgs
    assert ("credits", "must be > 0") in msgs
    assert ("total_workload_hours", "must be >= 0") in msgs

    # numeric zero preserved end-to-end
    courses = client.get("/api/courses").json()
    zero = next(c for c in courses if c["course_code"] == "CS205" and c["institution"] == "InstY")
    assert zero["versions"][0]["total_workload_hours"] == 0
    assert zero["versions"][0]["credits"] == 3


def test_records_nan_identifiers_normalised(client):
    _make_case(client, "CSV-NORM-3")
    csv_body = (
        "case_code,role,course_code,course_title,institution,credits,"
        "total_workload_hours,curriculum_version,verified,grade\n"
        "CSV-NORM-3,source,nan,Nan Course,InstZ,3,40,nan,1,9.0\n"
        "CSV-NORM-3,source,CS301,None Course,InstZ,3,40,none,1.0,A\n"
    ).encode()
    data = _records_import(client, csv_body)
    # course_code cell "nan" is a missing marker -> required error, NOT a
    # course created with code "nan"
    assert any(
        e["column"] == "course_*" for e in data["row_errors"]
    ), data
    courses = client.get("/api/courses").json()
    assert not any(c["course_code"].lower() in ("nan", "none") for c in courses)

    # second row: version "none" -> default "v1"; verified 1.0 -> True
    ok = next(c for c in courses if c["course_code"] == "CS301")
    assert ok["versions"][0]["version_label"] == "v1"
    records = client.get("/api/records").json()
    rec = next(
        r
        for r in records
        if r.get("course_version_id") == ok["versions"][0]["id"]
    )
    assert rec["verified"] is True


def test_records_malformed_numeric_column_no_exception(client):
    _make_case(client, "CSV-NORM-4")
    csv_body = (
        "case_code,role,course_code,course_title,institution,credits,total_workload_hours\n"
        # missing credits only -> credits error (one row-level error per row)
        "CSV-NORM-4,source,CS401,No Credits,InstW,,40\n"
        # missing workload only -> workload error
        "CSV-NORM-4,source,CS402,No Workload,InstW,3,\n"
        # numeric columns absent entirely -> row errors, HTTP 200, no exception
        + "CSV-NORM-4,source,CS403,No Columns,InstW\n"
    ).encode()
    data = _records_import(client, csv_body)
    assert data["imported"] == 0, data
    by_row = {e["row"]: (e["column"], e["message"]) for e in data["row_errors"]}
    assert by_row[2] == ("credits", "required")
    assert by_row[3] == ("total_workload_hours", "required")
    assert by_row[4] == ("credits", "required")
