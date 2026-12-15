"""Uploaded tables as people really save them: Excel workbooks, Excel's CSV
variants, title rows, and row numbers that match the file."""

import io
import zipfile

import pytest

from app.core import table_files
from app.core.permissions import TWO_FA_SESSION_KEY
from app.extensions import db
from app.listings.contacts import parse_office_csv
from app.listings.import_services import import_listings, parse_listing_csv
from app.listings.models import Listing
from app.listings.services import ListingServiceError
from app.users.services import create_user

HEAD = "taloyhtio;osoite;kaupunki;maakunta;remonttityyppi\r\n"
ROW = "As Oy Ääkkönen;Katu 1;Tampere;Pirkanmaa;Putkiremontti\r\n"
EXPECTED = {
    "taloyhtio": "As Oy Ääkkönen",
    "osoite": "Katu 1",
    "kaupunki": "Tampere",
    "maakunta": "Pirkanmaa",
    "remonttityyppi": "Putkiremontti",
}
MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _xlsx(*sheets, prolog=""):
    """A workbook as Excel writes it. A sheet = {row number: {column: cell xml}}."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        tabs = "".join(f'<sheet name="T{i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, len(sheets) + 1))
        z.writestr("xl/workbook.xml", f'<workbook {MAIN} xmlns:r="{REL}"><sheets>{tabs}</sheets></workbook>')
        rels = "".join(f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>',
        )
        z.writestr(
            "xl/sharedStrings.xml",
            f"<sst {MAIN}><si><t>Pirkanmaa</t></si><si><r><t>As Oy </t></r><r><t>Koivu</t></r></si></sst>",
        )
        z.writestr(
            "xl/styles.xml",
            f'<styleSheet {MAIN}><numFmts><numFmt numFmtId="164" formatCode="d\\.m\\.yyyy"/></numFmts>'
            '<cellXfs><xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="9"/></cellXfs></styleSheet>',
        )
        for i, rows in enumerate(sheets, start=1):
            body = "".join(
                f'<row r="{n}">' + "".join(xml.replace("<c", f'<c r="{col}{n}"', 1) for col, xml in cells.items()) + "</row>"
                for n, cells in rows.items()
            )
            z.writestr(f"xl/worksheets/sheet{i}.xml", f"{prolog}<worksheet {MAIN}><sheetData>{body}</sheetData></worksheet>")
    return out.getvalue()


def _t(text):
    return f'<c t="inlineStr"><is><t>{text}</t></is></c>'


def _workbook():
    return _xlsx(
        {},  # an empty first sheet is skipped
        {
            1: {"A": _t("Kohteet 2026")},
            3: {
                "A": _t("Taloyhtiö"), "B": _t("Maakunta"), "C": _t("Remonttityyppi"), "D": _t("Rakennusvuosi"),
                "E": _t("Julkaistu"), "F": _t("Varmuus"), "G": _t("Osoite"),
            },
            # G is missing on row 4, D on row 6: cells keep their own columns
            4: {
                "A": '<c t="s"><v>1</v></c>', "B": '<c t="s"><v>0</v></c>', "C": _t("Putkiremontti"),
                "D": "<c><v>1974</v></c>", "E": '<c s="1"><v>46357</v></c>', "F": '<c s="2"><v>0.8</v></c>',
            },
            6: {"A": _t("As Oy Virhe"), "B": _t("Ruotsi"), "C": _t("Putkiremontti"), "G": _t("Katu 2")},
        },
    )


@pytest.mark.parametrize(
    "data",
    [
        (HEAD + ROW).encode(),
        (HEAD + ROW).encode("utf-8-sig"),
        (HEAD + ROW).encode("cp1252"),
        (HEAD + ROW).encode("utf-16"),
        (HEAD + ROW).replace(";", "\t").encode("utf-16"),
        (HEAD + ROW).replace(";", ",").encode(),
        (HEAD + ROW).replace("\r\n", "\r").encode(),
        ("sep=;\r\n" + HEAD + ROW).encode(),
        ("Kohteet 2026, syksy, versio 2, luonnos, oma;;;;\r\n\r\n" + HEAD + ROW).encode(),
    ],
    ids=["utf8", "bom", "cp1252", "utf16", "unicode-text", "comma", "cr", "sep-line", "title-row"],
)
def test_csv_variants_give_the_same_row(data):
    assert parse_listing_csv(data) == [EXPECTED]


def test_excel_workbook():
    rows = parse_listing_csv(_workbook())
    assert rows[0] == {
        "taloyhtio": "As Oy Koivu", "maakunta": "Pirkanmaa", "remonttityyppi": "Putkiremontti",
        "build_year": "1974", "published_at": "2026-12-01", "confidence": "80%",
    }
    assert rows[1]["osoite"] == "Katu 2"
    assert [row.line for row in rows] == [4, 6]


def test_a_very_long_cell_is_not_a_server_error():
    assert len(parse_listing_csv((HEAD + ROW.replace("Katu 1", "x" * 200_000)).encode())[0]["osoite"]) == 200_000


def test_row_number_counts_blank_rows_and_multiline_cells_like_excel():
    data = HEAD + ROW.replace("Katu 1", '"Katu 1\nB-talo"') + "\r\n;;;;\r\n" + ROW
    assert [row.line for row in parse_listing_csv(data.encode())] == [2, 5]


@pytest.mark.parametrize(
    "data, message",
    [
        (b"\xd0\xcf\x11\xe0" + b"\x00" * 600, ".xls"),
        (b"PK\x03\x04" + bytes(range(256)), "ei voitu lukea"),
        (_xlsx({1: {"A": _t("x")}}, prolog='<!DOCTYPE x [<!ENTITY a "b">]>'), "ei voitu lukea"),
        (_xlsx({}), "tyhjä"),
        (b"taloyhtio;kaupunki\r\nAs Oy A;Tampere\r\n", "Löytyneet otsikot: taloyhtio, kaupunki"),
    ],
)
def test_unreadable_files_get_a_clear_message(data, message):
    with pytest.raises(ListingServiceError) as exc:
        parse_listing_csv(data)
    assert message in exc.value.message


def test_office_list_from_excel():
    data = _xlsx({1: {"A": _t("isannointitoimisto"), "B": _t("puhelin")}, 2: {"A": _t("Isännöinti Oy"), "B": _t("03 123 4567")}})
    assert parse_office_csv(data)[0]["name"] == "Isännöinti Oy"


def test_everyday_renovation_names(app):
    with app.app_context():
        row = {**EXPECTED, "remonttityyppi": "Linjasaneeraus, kattoremontti"}
        assert import_listings([row])["errors"] == []
        assert {r.remonttityyppi for r in Listing.query.one().renovations} == {
            "Putkiremontti", "Katto- ja vesikattoremontti",
        }


def _upload(app, client, data, name):
    with app.app_context():
        admin = create_user("sa-table@test.com", "securepassword1", role="superadmin", organization_id=None)
        admin.totp_enabled = True
        db.session.commit()
    client.post("/auth/login", data={"email": "sa-table@test.com", "password": "securepassword1"})
    with client.session_transaction() as sess:
        sess[TWO_FA_SESSION_KEY] = True
    return client.post(
        "/admin/catalogue/import",
        data={"file": (io.BytesIO(data), name)},
        content_type="multipart/form-data",
        follow_redirects=True,
    ).get_data(as_text=True)


def test_upload_page_takes_excel_and_names_the_right_row(app, client):
    html = _upload(app, client, _workbook(), "kohteet.xlsx")
    assert "Tuotu 1 uutta" in html
    assert "rivi 6: Tuntematon maakunta: Ruotsi" in html
    assert ".xlsx" in html


def test_too_big_file_is_refused_not_cut(app, client, monkeypatch):
    monkeypatch.setattr(table_files, "MAX_FILE_BYTES", 100)
    html = _upload(app, client, (HEAD + ROW * 5).encode(), "kohteet.csv")
    assert "liian suuri" in html
    with app.app_context():
        assert Listing.query.count() == 0
