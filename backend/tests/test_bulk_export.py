import csv
import io
from types import SimpleNamespace

import pandas as pd
import pytest
from api.v1.endpoints.bulk import _sheet_rows, _scored_csv, _email_export_bucket
from models.models import EmailStatus


def test_upload_preview_and_export_choose_same_email_column():
    from api.v1.endpoints import bulk
    raw = b"Mailing Address,Work Email,Reply @ HQ\nDelhi,a@example.com,yes\n"
    frame = bulk._read_file(raw, "data.csv")
    assert bulk._detect_email_column(frame) == "Work Email"
    assert bulk._split_preview(raw, "data.csv")["unique"] == 1
    assert _sheet_rows(raw, "data.csv")[1] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,detail", [
    (b"", "empty"),
    (b" \n\n", "empty"),
    (b"a@example.com\nb@example.com\n", "header"),
])
async def test_bad_csv_rejected_before_creating_job(raw, detail):
    from fastapi import HTTPException, UploadFile
    from api.v1.endpoints.bulk import bulk_upload
    with pytest.raises(HTTPException) as exc:
        await bulk_upload(UploadFile(io.BytesIO(raw), filename="data.csv"))
    assert exc.value.status_code == 400
    assert detail in exc.value.detail.lower()


def export(raw, selected="all", name="data.csv"):
    results = {"a@example.com": (94, "safe"), "b@example.com": (0, "unsafe"),
               "c@example.com": (60, "risky")}
    body = "".join(_scored_csv(_sheet_rows(raw, name), results, selected))
    return list(csv.reader(io.StringIO(body)))


def test_preserve_csv_and_duplicates():
    raw = ('ID,email,Name,Name,\r\n001, A@example.com ,"a,b",NA,\r\n'
           '002,a@example.com,B,,\r\n003,b@example.com,C,,\r\n'
           '004,c@example.com,D,,\r\n005,,E,,').encode()
    original = list(csv.reader(io.StringIO(raw.decode())))
    rows = export(raw)
    assert [row[:-2] for row in rows] == original
    assert [row[-2:] for row in rows] == [["Score","Status"],["94","Safe"],["94","Safe"],
                                         ["0","Unsafe"],["60","Risky"],["",""]]
    assert export(raw,"safe") == rows[:3]
    assert export(raw,"unsafe") == [rows[0], rows[3]]
    assert export(raw,"risky") == [rows[0], rows[4]]


def test_excel_columns_are_not_overwritten():
    f = io.BytesIO()
    pd.DataFrame([["001","a@example.com","original","lead"]],columns=["ID","Email","Score","Status"]).to_excel(f,index=False)
    assert export(f.getvalue(),name="sheet.xlsx") == [
        ["ID","Email","Score","Status","Verification Score","Verification Status"],
        ["001","a@example.com","original","lead","94","Safe"]]


@pytest.mark.parametrize("status,role,disposable,expected", [
    (EmailStatus.verified,False,False,"safe"),
    (EmailStatus.verified,True,False,"safe"),
    (EmailStatus.verified,False,True,"unsafe"),
    (EmailStatus.uncertain,False,False,"unknown"),
    (EmailStatus.error,False,True,"error"),
])
def test_export_status(status, role, disposable, expected):
    assert _email_export_bucket(SimpleNamespace(status=status,role_based=role,
        disposable=disposable,catch_all=False)) == expected


@pytest.mark.parametrize("selected", ["all", "safe"])
def test_reuploaded_sheet_has_only_original_four_columns_plus_two(selected):
    raw = (b"Name,Email,City,Phone No,ev_status,ev_score,ev_mx_found,ev_reason_code,Score,Status\n"
           b"Alex,a@example.com,Delhi,001234,invalid,0,False,NO_MX_RECORDS,0,Unsafe\n")
    expected = [["Name","Email","City","Phone No","Score","Status"],
                ["Alex","a@example.com","Delhi","001234","94","Safe"]]
    assert export(raw, selected) == expected
    assert export(b"Name,Email,City,Phone No\nAlex,a@example.com,Delhi,001234\n",selected) == expected
    assert export(b"Name,Email,City,Phone No,Score,Status\nAlex,a@example.com,Delhi,001234,94,Safe\n",selected) == expected


def test_old_email_only_export_drops_verifier_fields():
    raw = b"email,ev_status,ev_score,ev_smtp_response_code,ev_confidence\nb@example.com,invalid,0,550,High\n"
    assert export(raw) == [["email","Score","Status"],["b@example.com","0","Unsafe"]]


def test_missing_sheet_filters_saved_results_only():
    from api.v1.endpoints.bulk import _available_sheet
    results = {"a@example.com":(90,"safe"), "b@example.com":(0,"unsafe")}
    body = "".join(_scored_csv(_available_sheet(results), results, "unsafe"))
    assert list(csv.reader(io.StringIO(body))) == [["Email","Score","Status"],["b@example.com","0","Unsafe"]]


def test_restore_validates_rows_and_never_overwrites(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from api.v1.endpoints.bulk import _restore_original
    from utils import file_utils
    monkeypatch.setattr(file_utils, "UPLOAD_BASE_DIR", tmp_path)
    content = b"email,city\na@example.com,Delhi\n"
    with pytest.raises(HTTPException):
        _restore_original("job","test.csv",content,{"b@example.com"},1,0)
    _restore_original("job","test.csv",content,{"a@example.com"},1,0)
    assert (tmp_path/"job"/"test.csv").read_bytes() == content
    with pytest.raises(HTTPException):
        _restore_original("job","test.csv",content,set(),1,0)


def test_idn_single_bulk_and_export_share_one_address():
    from api.v1.endpoints.bulk import _count_unique_and_duplicates
    from api.external.v1.endpoints.bulk import _count_unique_and_duplicates as external_count
    from schemas.schemas import EmailVerifyRequest
    key = "qa@b\u00fccher.example.net"
    alias = "qa@xn--bcher-kva.example.net"
    raw = f"Email\n{alias}\n{key}\n".encode()
    frame = pd.read_csv(io.BytesIO(raw))
    assert EmailVerifyRequest(email=alias).email == key
    assert _count_unique_and_duplicates(frame, "Email") == external_count(frame, "Email") == ([key], 1)
    output = "".join(_scored_csv(_sheet_rows(raw, "input.csv"), {key: (0, "unsafe")}, "unsafe"))
    assert list(csv.reader(io.StringIO(output)))[1:] == [[alias, "0", "Unsafe"], [key, "0", "Unsafe"]]


@pytest.mark.parametrize("name,role", [("support1234", False), ("support123+tag", True),
                                      ("support1", True), ("it2", False)])
def test_role_suffix_length(name, role):
    from validators.syntax_validator import is_role_based
    assert is_role_based(name + "@example.net") is role


@pytest.mark.parametrize("raw", [
    b"Name,Email\nAna,a@example.com,cc@example.com\nBen,b@example.com,dd@example.com\n",
    b"Name,Email\nAna,a@example.com\nBen,b@example.com,extra\n",
    b'Name,Email\nAna,"a@example.com\n',
])
def test_bad_csv_is_never_shifted_or_treated_as_a_list(raw):
    from api.v1.endpoints import bulk
    from api.external.v1.endpoints import bulk as external
    from fastapi import HTTPException
    for reader in (bulk._read_file, external._read_file):
        with pytest.raises(HTTPException) as exc:
            reader(raw, "input.csv")
        assert exc.value.status_code == 400


@pytest.mark.parametrize("raw", [
    b"  \n\t\nName,Email\nAna,a@example.com\n",
    b"Name,Contact\n" + b"Ana,\n" * 45 + b"Ben,a@example.com\n",
    b"Email Status,Work Email\nActive,a@example.com\n",
    b"Email_Score,Email-Verification,Email Address\n10,valid,a@example.com\n",
    b'Name,Work Email\n"Ana,\nBen",a@example.com\n',
])
def test_preview_upload_and_download_match_sparse_or_ambiguous_headers(raw):
    from api.v1.endpoints import bulk
    df = bulk._read_file(raw, "input.csv")
    column = bulk._detect_email_column(df)
    assert bulk._count_unique_and_duplicates(df, column) == (["a@example.com"], 0)
    assert bulk._split_preview(raw, "input.csv")["unique"] == 1
    assert export(raw)[-1][-2:] == ["94", "Safe"]


@pytest.mark.parametrize("late", [b"45,Interested", b",", b"90,Safe"])
def test_keep_business_fields_even_when_initial_rows_are_blank(late):
    raw = b"Email,Score,Status\n" + b"a@example.com,,\n" * 50 + b"b@example.com," + late + b"\n"
    rows = export(raw)
    assert rows[0] == ["Email", "Score", "Status", "Verification Score", "Verification Status"]
    assert rows[-1] == ["b@example.com", *late.decode().split(","), "0", "Unsafe"]
    assert len(rows) == 52


def test_keep_late_business_data_even_after_verifier_like_values():
    raw = b"Email,Score,Status\na@example.com,94,Safe\nb@example.com,70,Prospect\n"
    assert export(raw)[-1][1:3] == ["70", "Prospect"]
    assert export(b"Email,Score,Status\na@example.com,,Error\n")[0] == ["Email", "Score", "Status"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["local:job/input.xlsx", "archive/input.xlsx"])
async def test_retry_leaves_file_io_and_column_detection_to_worker(key, monkeypatch):
    from fastapi import BackgroundTasks
    from unittest.mock import AsyncMock, Mock
    from api.v1.endpoints import bulk
    from services import s3_service
    from models.models import JobStatus
    job = SimpleNamespace(status=JobStatus.failed, file_name="input.xlsx", s3_key=key,
                          total=10, force_fresh=True)
    db = AsyncMock()
    result = Mock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result
    db.scalar.return_value = 1
    tasks = BackgroundTasks()
    monkeypatch.setattr(bulk, "local_upload_path", lambda *_: pytest.fail("local read in request"))
    monkeypatch.setattr(s3_service, "download_file_from_s3", lambda *_: pytest.fail("S3 read in request"))
    response = await bulk.retry_job("job", db, tasks)
    assert response.total_emails == 10 and job.status == JobStatus.processing
    assert len(tasks.tasks) == 1
    assert tasks.tasks[0].args == ("job", key, None, True)


def test_blank_positional_headers_are_preserved():
    raw = b",,\nAna,a@example.com,ABC\n"
    assert export(raw) == [["", "", "", "Score", "Status"],
                           ["Ana", "a@example.com", "ABC", "94", "Safe"]]


@pytest.mark.asyncio
async def test_inconsistent_csv_rejected_before_saving_or_splitting():
    from api.v1.endpoints import bulk
    from fastapi import HTTPException, UploadFile
    from unittest.mock import Mock
    raw = b"Name,Email\nAna,a@example.com,cc@example.com\n"
    for split in (False, True):
        db = Mock()
        file = UploadFile(io.BytesIO(raw), filename="data.csv")
        with pytest.raises(HTTPException) as exc:
            await bulk.bulk_upload(file, db=db, split_multiple=split)
        assert exc.value.status_code in (400, 422)
        assert "extra columns" in exc.value.detail
        db.add.assert_not_called()
