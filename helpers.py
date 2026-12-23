from uuid import UUID
from neo4j import GraphDatabase
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from dotenv import load_dotenv
import os

# Load environment variables
load_dotenv()

NEO4J_URI = os.getenv("NEO4J_URI")
NEO4J_USER = os.getenv("NEO4J_USERNAME")
NEO4J_PASS = os.getenv("NEO4J_PASSWORD")
NEO4J_DB = os.getenv("NEO4J_DATABASE")


def create_driver():
    return GraphDatabase.driver(
        NEO4J_URI,
        auth=(NEO4J_USER, NEO4J_PASS),
        max_connection_lifetime=300,
        liveness_check_timeout=30,
        connection_acquisition_timeout=15,
    )


# Initialize Neo4j driver
driver = create_driver()


# Utility function to run Cypher queries
def serialize_params(params):
    if isinstance(params, dict):
        return {k: serialize_params(v) for k, v in params.items()}
    if isinstance(params, UUID):
        return str(params)
    if isinstance(params, list):
        return [serialize_params(v) for v in params]
    return params


async def run_query(query: str, parameters: dict = {}):
    global driver
    params = serialize_params(parameters)

    for attempt in range(2):
        try:
            with driver.session(database=NEO4J_DB) as session:
                result = session.run(query, params)
                return list(result)  # Fetch all records before session closes
        except (ServiceUnavailable, SessionExpired):
            if attempt == 1:
                raise
            # Recreate driver/pool to discard defunct Bolt connections
            try:
                driver.close()
            except Exception:
                pass
            driver = create_driver()