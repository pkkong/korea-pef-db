import sqlite3
import unittest

from services.gp.src import gp_service_pages as pages


class GpPeopleOrder(unittest.TestCase):
    def test_korean_names_first_then_english_only_within_a_title(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE person (person_id INTEGER, person_name_ko TEXT, person_name_en TEXT,
                current_title TEXT, profile_status TEXT, primary_source_url TEXT);
            CREATE TABLE person_role (person_id INTEGER, org_type TEXT, org_id TEXT, title TEXT, team TEXT,
                is_current INTEGER, source_url TEXT, source_title TEXT, source_grade TEXT);
            """
        )
        people = [(1, "Jeonghwan Kim", "Partner"), (2, "김광일", "Partner"), (3, "Byungok Na", "Managing Director"),
                  (4, "부재훈", "Partner"), (5, "차영수", "Operating Partner")]
        for pid, name, title in people:
            conn.execute("INSERT INTO person VALUES (?,?,?,?,?,?)", (pid, name, name, title, "active", "https://x"))
            conn.execute("INSERT INTO person_role VALUES (?,?,?,?,?,?,?,?,?)",
                         (pid, "GP", "2", title, "", 1, "https://x", "", "official"))
        order = [row["person_name_ko"] for row in pages._read_gp_people(conn)["2"]]
        self.assertEqual(order, ["김광일", "부재훈", "Jeonghwan Kim", "차영수", "Byungok Na"])


if __name__ == "__main__":
    unittest.main()
