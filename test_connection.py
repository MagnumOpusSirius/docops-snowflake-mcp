"""Connect to Snowflake exactly as the MCP server will (MCP_SVC + key pair) and verify least privilege.

    export SNOWFLAKE_ACCOUNT=<orgname-accountname>
    .venv/bin/python test_connection.py
"""

import os
import sys

import snowflake.connector
from snowflake.connector.errors import ProgrammingError


def connect():
    return snowflake.connector.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        user="MCP_SVC",
        authenticator="SNOWFLAKE_JWT",          # key-pair auth, no password exists
        private_key_file="keys/rsa_key.p8",
        role="DOCOPS_READER",
        warehouse="DOCOPS_WH",
        database="DOCOPS",
        schema="CORE",
        session_parameters={"QUERY_TAG": "docops-mcp:test_connection"},  # shows up in query history
    )


def main() -> int:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT CURRENT_USER(), CURRENT_ROLE(), CURRENT_SECONDARY_ROLES()")
        print("identity:", cur.fetchone())

        cur.execute("SELECT COUNT(*) FROM DOCUMENTS")
        print("documents visible:", cur.fetchone()[0])

        cur.execute("SELECT department, quarter, avg_approval_days FROM KPI_BY_DEPT_QUARTER "
                    "WHERE department = %s ORDER BY quarter", ("Pharmacovigilance",))
        print("PV approval days:", cur.fetchall())

        try:
            cur.execute("DELETE FROM DOCUMENTS WHERE FALSE")   # can never remove rows, only tests the privilege
        except ProgrammingError as e:
            print("write blocked as expected:", e.msg.splitlines()[0])
            return 0
        print("FAIL: MCP_SVC was able to run DELETE. Check grants and secondary roles.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
