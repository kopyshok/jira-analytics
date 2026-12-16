"""Импорт отпусков из Excel."""
from datetime import date
from io import BytesIO
import re
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.styles import PatternFill

from app.database import get_db
from app.main import app
from app.models import Absence, AbsenceReason, Employee, EmployeeTeam

URL = "/api/v1/capacity/absences/import"
ROW = {"employee_id": "e", "start_date": "2027-01-03", "end_date": "2027-01-10"}


@pytest.fixture
def client(testclient_db_session):
    db = testclient_db_session
    db.add_all([
        Employee(id="e", display_name="Иванов Иван", jira_account_id="ivan"),
        AbsenceReason(id="v", code="vac", label="Отпуск", is_planned=True),
    ])
    db.flush()
    db.add(EmployeeTeam(employee_id="e", team="ERP", left_at=date(2027, 2, 1)))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db)


def book():
    wb = Workbook()
    sheet = wb.active
    sheet.append(["ФИО", "С", "По"])
    sheet.append(["Иванов Иван", date(2027, 1, 3), date(2027, 1, 10)])
    calendar = wb.create_sheet("График")
    calendar.append(["ФИО", date(2027, 1, 3)])
    calendar.append(["Иванов Иван"])
    calendar["B2"].fill = PatternFill("solid", fgColor="00FF00")
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def scan(client, team="ERP"):
    return client.post(URL + "/scan", params={"team": team}, content=book()).json()


def test_preview_and_confirm(client, testclient_db_session):
    sheets = scan(client)
    assert sheets[0]["rows"][1][1] == "2027-01-03"
    assert sheets[1]["colors"]["1:1"] == "#00FF00"
    assert testclient_db_session.query(Absence).count() == 0
    mapping = {"header": 0, "person": 0, "start": 1, "end": 2, "mode": "list"}
    body = {"team": "ERP", "reason_id": "v", "rows": [ROW],
            "signature": sheets[0]["signature"], "mapping": mapping}
    assert client.post(URL, json=body).status_code == 201
    assert scan(client)[0]["mapping"]["person"] == 0
    assert scan(client, "Other")[0]["mapping"] is None
    assert client.post(URL, json=body).status_code == 409
    assert testclient_db_session.query(Absence).count() == 1


@pytest.mark.parametrize("change", [
    {"start_date": "2027-01-10"}, {"end_date": "2026-01-10"},
    {"employee_id": "unknown"}, {"end_date": "2027-02-01"},
])
def test_bad_row_cancels_import(client, testclient_db_session, change):
    result = client.post(URL, json={"team": "ERP", "reason_id": "v", "rows": [ROW, ROW | change]})
    assert result.status_code in (409, 422)
    assert testclient_db_session.query(Absence).count() == 0


def test_invalid_workbook(client):
    result = client.post(URL + "/scan?team=ERP", content=b"broken")
    assert result.status_code == 422
    assert "парол" not in result.json()["detail"]


def test_export_with_capitalized_shared_strings(client):
    out = BytesIO()
    with ZipFile(BytesIO(book())) as src, ZipFile(out, "w") as dst:
        for path in src.namelist():
            contents = src.read(path)
            if path == "[Content_Types].xml":
                contents = contents.replace(b"</Types>", (
                    b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.'
                    b'openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>'
                ))
            elif path == "xl/worksheets/sheet1.xml":
                contents = re.sub(b't="inlineStr"><is>.*?</is>', b't="s"><v>0</v>', contents, count=1)
            dst.writestr(path, contents)
        dst.writestr("xl/SharedStrings.xml", (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>Сотрудник</t></si></sst>'
        ))
    result = client.post(URL + "/scan?team=ERP", content=out.getvalue())
    assert result.status_code == 200
    assert result.json()[0]["rows"][0][0] == "Сотрудник"


def test_suggest_filters_private_words_and_checks_indexes(client, monkeypatch):
    from app.api.endpoints import absence_import

    columns = [dict(label=label, dates=0, names=0, texts=2)
               for label in ["ФИО Иванов", "начало 01.01.2027", "окончание"]]
    assert client.post(URL + "/suggest", json=columns).status_code == 503

    class Fake:
        end = 2

        async def structured_json(self, prompt, schema):
            assert "иванов" not in prompt.lower() and "2027" not in prompt
            assert "фио" in prompt
            return {"person": 0, "start": 1, "end": self.end}, {}

    model = Fake()
    monkeypatch.setattr(absence_import, "get_llm_provider", lambda db: model)
    app.dependency_overrides[absence_import.require_ai_enabled] = lambda: None
    try:
        assert client.post(URL + "/suggest", json=columns).json()["end"] == 2
        model.end = 3
        assert client.post(URL + "/suggest", json=columns).status_code == 422
    finally:
        app.dependency_overrides.pop(absence_import.require_ai_enabled)


def test_reject_other_team_and_unplanned_reason(client, testclient_db_session):
    db = testclient_db_session
    db.add(AbsenceReason(id="u", code="unplanned", label="Больничный", is_planned=False))
    db.commit()
    for team, reason in [("Other", "v"), ("ERP", "u")]:
        assert client.post(URL, json={"team": team, "reason_id": reason, "rows": [ROW]}).status_code == 422
    assert db.query(Absence).count() == 0


def test_sparse_calendar_and_title(client):
    wb = Workbook()
    sheet = wb.active
    sheet.append(["Компания", "2027"])
    sheet.append([])
    sheet.append(["ФИО", date(2027, 1, 1), date(2027, 1, 2)])
    sheet.append(["Иванов", None, "О"])
    out = BytesIO()
    wb.save(out)
    result = client.post(URL + "/scan?team=ERP", content=out.getvalue()).json()[0]
    assert result["header"] == 2
    assert result["rows"][3] == ["Иванов", "", "О"]
