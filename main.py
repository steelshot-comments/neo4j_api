import uvicorn
from fastapi import FastAPI, HTTPException, Body, Request, Depends
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.status import HTTP_500_INTERNAL_SERVER_ERROR
import json
import logging
import time
import uuid
from models import *
from helpers import *
from jwt_auth import require_user, require_user_or_internal

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# FastAPI instance
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Or restrict to specific frontend origins
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def wrap_success_responses(request: Request, call_next):
    body = await request.body()
    print("📥 Raw body:", body)
    print("📋 Headers:", request.headers)
    try:
        response = await call_next(request)

        # Skip wrapping errors or already-JSON responses
        if response.status_code >= 400:
            return response

        # Only wrap JSON responses
        if hasattr(response, "media_type") and response.media_type == "application/json":
            body = b"".join([chunk async for chunk in response.body_iterator])
            response.body_iterator = iter([body])
            try:
                data = json.loads(body)
            except Exception:
                data = body.decode()

            # If already has 'success', leave it
            if isinstance(data, dict) and "success" in data:
                return response

            message = "Success"
            if isinstance(data, dict) and "message" in data:
                message = data.pop("message")

            # Wrap into standard format
            wrapped = {
                "success": True,
                "message": message,
                "data": data,
            }
            finalResponse = JSONResponse(content=wrapped, status_code=response.status_code)
            print("📥 Response:", finalResponse)
            return finalResponse
        return response
    except Exception as e:
        # Let global handler deal with unhandled errors
        raise e

INTERNAL_KEYS = ["user_id", "graph_id", "project_id", "_dedup_key"]


def compute_dedup_key(labels: list[str], props: dict):
    """Return (dedup_key, match_prop, match_val) for canonical node deduplication."""
    primary = labels[0] if labels else ""
    props = props or {}

    def clean(val):
        return str(val).strip().lower() if val is not None else ""

    if primary == "Domain" and props.get("domain"):
        v = clean(props["domain"]).rstrip(".")
        return f"Domain:{v}", "domain", v
    if primary == "IP Address" and props.get("ip"):
        v = clean(props["ip"])
        return f"IP Address:{v}", "ip", v
    if primary == "Email" and props.get("address"):
        v = clean(props["address"])
        return f"Email:{v}", "address", v
    if primary == "Username" and props.get("username"):
        v = clean(props["username"])
        return f"Username:{v}", "username", v
    if primary == "Phone Number" and props.get("number"):
        v = clean(props["number"])
        return f"Phone Number:{v}", "number", v
    if primary == "PhoneInfo" and (props.get("number") or props.get("international")):
        v = clean(props.get("number") or props.get("international"))
        return f"PhoneInfo:{v}", "number" if props.get("number") else None, v
    if primary == "Carrier" and props.get("name"):
        v = clean(props["name"])
        return f"Carrier:{v}", "name", v
    if primary == "Port" and props.get("port") is not None:
        ip = clean(props.get("ip", ""))
        proto = clean(props.get("protocol", "tcp"))
        port = clean(props.get("port"))
        return f"Port:{ip}|{proto}|{port}", None, None
    if primary == "ASN" and (props.get("as") or props.get("asname") or props.get("org")):
        v = clean(props.get("as") or props.get("asname") or props.get("org"))
        return f"ASN:{v}", "as" if props.get("as") else None, v
    if primary == "Location" and (props.get("country") or props.get("city")):
        return f"Location:{clean(props.get('country', ''))}|{clean(props.get('region', ''))}|{clean(props.get('city', ''))}", None, None
    if primary == "WhoisRecord" and props.get("domain"):
        v = clean(props["domain"]).rstrip(".")
        return f"WhoisRecord:{v}", "domain", v
    if primary == "DNSRecord" and props.get("value"):
        return f"DNSRecord:{clean(props.get('type', ''))}|{clean(props.get('value', ''))}", None, None
    if primary == "Site" and props.get("url"):
        v = clean(props["url"]).rstrip("/")
        return f"Site:{v}", "url", v
    if primary == "File" and (props.get("File Name") or props.get("file_name")):
        v = clean(props.get("File Name") or props.get("file_name"))
        return f"File:{v}", "File Name" if props.get("File Name") else "file_name", v
    if props.get("url"):
        v = clean(props["url"]).rstrip("/")
        return f"{primary}:url:{v}", "url", v
    if props.get("name"):
        v = clean(props["name"])
        return f"{primary}:name:{v}", "name", v
    return None, None, None


# Route to add (or merge/deduplicate) nodes
@app.post("/add-node")
async def add_node(
    request: NodeCreateRequest,
    auth_ctx: dict = Depends(require_user_or_internal),
):
    user_id = str(request.user_id) if auth_ctx.get("internal") else str(auth_ctx["uid"])
    project_id = str(request.project_id)
    graph_id = str(request.graph_id)

    dedup_nodes = []
    plain_nodes = []
    for node in request.nodes:
        dedup_key, match_prop, match_val = compute_dedup_key(node.labels, node.properties)
        item = {
            "labels": node.labels,
            "primary_label": node.labels[0] if node.labels else "",
            "properties": node.properties,
            "dedup_key": dedup_key,
            "match_prop": match_prop,
            "match_val": match_val,
        }
        if dedup_key:
            dedup_nodes.append(item)
        else:
            plain_nodes.append(item)

    formatted_nodes = []

    if dedup_nodes:
        # Backfill _dedup_key onto any pre-existing node created before dedup existed
        backfill_query = """
        UNWIND $nodes AS node
        WITH node WHERE node.match_prop IS NOT NULL AND node.match_val IS NOT NULL
        MATCH (existing)
        WHERE NOT existing:GraphMeta
          AND existing.user_id = $user_id
          AND existing.project_id = $project_id
          AND existing.graph_id = $graph_id
          AND existing._dedup_key IS NULL
          AND node.primary_label IN labels(existing)
          AND toLower(trim(toString(existing[node.match_prop]))) = node.match_val
        SET existing._dedup_key = node.dedup_key
        """
        await run_query(backfill_query, {
            "nodes": dedup_nodes,
            "user_id": user_id,
            "project_id": project_id,
            "graph_id": graph_id,
        })

        # Deduplicate within the same request batch too
        seen_keys = set()
        unique_dedup_nodes = []
        for item in dedup_nodes:
            if item["dedup_key"] in seen_keys:
                continue
            seen_keys.add(item["dedup_key"])
            unique_dedup_nodes.append(item)

        merge_query = """
        UNWIND $nodes AS node
        CALL apoc.merge.node(
            node.labels,
            {
                user_id: $user_id,
                project_id: $project_id,
                graph_id: $graph_id,
                _dedup_key: node.dedup_key
            },
            {uuid: randomUUID()},
            {}
        ) YIELD node AS n
        SET n += node.properties
        SET n.user_id = $user_id,
            n.project_id = $project_id,
            n.graph_id = $graph_id,
            n._dedup_key = node.dedup_key
        SET n.uuid = coalesce(n.uuid, randomUUID())
        RETURN elementId(n) AS id,
               labels(n) AS labels,
               apoc.map.removeKeys(n, $internal_keys) AS properties
        """
        result = await run_query(merge_query, {
            "nodes": unique_dedup_nodes,
            "user_id": user_id,
            "project_id": project_id,
            "graph_id": graph_id,
            "internal_keys": INTERNAL_KEYS,
        })
        for record in result:
            formatted_nodes.append({
                "id": record["id"],
                "labels": record["labels"],
                "properties": record["properties"],
            })

    if plain_nodes:
        create_query = """
        UNWIND $nodes AS node
        CREATE (n)
        SET n += node.properties
        SET n.uuid = randomUUID(),
            n.user_id = $user_id,
            n.graph_id = $graph_id,
            n.project_id = $project_id
        WITH n, node
        CALL apoc.create.addLabels(n, node.labels) YIELD node AS updatedNode
        RETURN elementId(n) AS id,
               labels(n) AS labels,
               apoc.map.removeKeys(n, $internal_keys) AS properties
        """
        result = await run_query(create_query, {
            "nodes": plain_nodes,
            "user_id": user_id,
            "project_id": project_id,
            "graph_id": graph_id,
            "internal_keys": INTERNAL_KEYS,
        })
        for record in result:
            formatted_nodes.append({
                "id": record["id"],
                "labels": record["labels"],
                "properties": record["properties"],
            })

    if not formatted_nodes:
        raise HTTPException(status_code=500, detail="Failed to add node")

    return {
        "message": "Nodes added successfully",
        "nodes": formatted_nodes,
    }

# @app.post("/debug")
# async def debug(req: dict):
#     print(req)
#     return req

# Route to view all nodes
@app.get("/view-nodes")
async def view_nodes(auth_ctx: dict = Depends(require_user)):
    query = "MATCH (n) WHERE NOT n:GraphMeta AND n.user_id = $user_id RETURN labels(n) AS labels, n AS node"
    result = await run_query(query, {"user_id": str(auth_ctx["uid"])})
    nodes = [{"labels": record["labels"], "properties": record["node"]} for record in result]
    return {"nodes": nodes}

# Route to list graphs within a project
@app.get("/graphs")
async def list_graphs(
    project_id: str,
    user_id: str | None = None,
    auth_ctx: dict = Depends(require_user),
):
    uid = str(auth_ctx["uid"])
    query = """
    MATCH (g:GraphMeta {user_id: $user_id, project_id: $project_id})
    RETURN g.id AS id, g.name AS name, g.created_at AS created_at
    ORDER BY g.created_at ASC
    """
    result = await run_query(query, {"user_id": uid, "project_id": str(project_id)})
    graphs = [
        {
            "id": str(project_id),
            "name": "Main Graph",
            "is_default": True,
            "created_at": 0,
        }
    ]
    seen_ids = {str(project_id)}
    for record in result:
        gid = str(record["id"])
        if gid in seen_ids:
            continue
        seen_ids.add(gid)
        graphs.append({
            "id": gid,
            "name": record["name"] or "Untitled Graph",
            "is_default": False,
            "created_at": record["created_at"] or 0,
        })
    return {"graphs": graphs}

# Route to create a new graph within a project
@app.post("/graphs")
async def create_graph(
    request: GraphCreateRequest,
    auth_ctx: dict = Depends(require_user),
):
    name = (request.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Graph name is required")
    graph_id = str(uuid.uuid4())
    created_at = time.time()
    query = """
    CREATE (g:GraphMeta {
        id: $id,
        name: $name,
        user_id: $user_id,
        project_id: $project_id,
        created_at: $created_at
    })
    RETURN g.id AS id, g.name AS name, g.created_at AS created_at
    """
    result = await run_query(query, {
        "id": graph_id,
        "name": name,
        "user_id": str(auth_ctx["uid"]),
        "project_id": str(request.project_id),
        "created_at": created_at,
    })
    if not result:
        raise HTTPException(status_code=500, detail="Failed to create graph")
    rec = result[0]
    return {
        "message": "Graph created successfully",
        "graph": {
            "id": str(rec["id"]),
            "name": rec["name"],
            "is_default": False,
            "created_at": rec["created_at"],
        },
    }

# Route to get the full graph (nodes + relationships)
@app.get("/graph")
async def get_graph(
    request: BaseRequest,
    auth_ctx: dict = Depends(require_user),
):
    query = """
    MATCH (n)
    WHERE NOT n:GraphMeta AND n.user_id = $user_id AND n.project_id = $project_id AND n.graph_id = $graph_id
    OPTIONAL MATCH (n)-[r]->(m)
    WHERE NOT m:GraphMeta AND m.user_id = $user_id AND m.project_id = $project_id AND m.graph_id = $graph_id
    RETURN {
        id: elementId(n),
        labels: labels(n),
        properties: apoc.map.removeKeys(n, ['user_id', 'project_id', 'graph_id', '_dedup_key'])
    } AS n, r, m
    """

    result = await run_query(query, {
        "user_id": str(auth_ctx["uid"]),
        "project_id": request.project_id,
        "graph_id": request.graph_id,
    })

    nodes = []
    seen_node_ids = set()
    edges = []
    seen_edge_ids = set()
    for record in result:
        if record["n"]:
            node = record["n"]
            node_id = str(node["id"])
            if node_id not in seen_node_ids:
                seen_node_ids.add(node_id)
                nodes.append({
                    "id": node_id,
                    "labels": node["labels"],
                    "properties": node["properties"]
                })
        r = record["r"]

        if r is not None:
            edge_id = str(r.element_id)
            if edge_id not in seen_edge_ids:
                seen_edge_ids.add(edge_id)
                edges.append({
                    "id": edge_id,
                    "source": str(r.nodes[0].element_id),
                    "target": str(r.nodes[1].element_id),
                    "label": r.type,
                    "rel_type": r.type,
                    "properties": dict(r),
                })
    
    return {"nodes": nodes, "edges": edges}

# Route to add a relationship
@app.post("/add-relationship")
async def add_relationship(
    request: RelationshipCreateRequest,
    auth_ctx: dict = Depends(require_user_or_internal),
):
    uid = str(request.user_id) if auth_ctx.get("internal") else str(auth_ctx["uid"])
    query = """
    UNWIND $pairs AS pair
    MATCH (a) WHERE elementId(a)=pair.from_node AND a.user_id = $user_id
    MATCH (b) WHERE elementId(b)=pair.to_node AND b.user_id = $user_id
    CALL apoc.merge.relationship(a, $relationship, {}, {}, b, {}) YIELD rel AS r
    RETURN collect(r) AS relationships
    """
    params = request.model_dump()
    params["user_id"] = uid
    result = await run_query(query, params)

    if not result:
        raise HTTPException(status_code=500, detail="Failed to create relationship")
    relationships = [
        {
            "id": str(rel.element_id),
            "type": rel.type,
            "source": str(rel.nodes[0].element_id),
            "target": str(rel.nodes[1].element_id),
        }
        for rel in result[0]["relationships"]
    ]
    return {"message": "Relationship created successfully", "relationship": relationships}

# Route to edit nodes
@app.put("/edit-nodes")
async def update_node(
    request: NodeUpdateRequest,
    auth_ctx: dict = Depends(require_user),
):
    if request.updates is None:
        raise HTTPException(status_code=400, detail="Updates are required")

    query = """
    MATCH (n)
    WHERE NOT n:GraphMeta
      AND elementId(n) = $id
      AND n.user_id = $user_id
      AND n.project_id = $project_id
      AND n.graph_id = $graph_id
    WITH n, {
        user_id: n.user_id,
        project_id: n.project_id,
        graph_id: n.graph_id,
        uuid: n.uuid
    } AS meta
    SET n = $updates
    SET n += meta
    RETURN {
        id: elementId(n),
        labels: labels(n),
        properties: apoc.map.removeKeys(n, ['user_id', 'graph_id', 'project_id', '_dedup_key'])
    } AS node
    """

    parameters = {
        "id": request.id,
        "user_id": str(auth_ctx["uid"]),
        "project_id": str(request.project_id),
        "graph_id": str(request.graph_id),
        "updates": request.updates,
    }
    result = await run_query(query, parameters)
    if not result:
        raise HTTPException(status_code=404, detail="No matching node found")
    updated = result[0]["node"]
    # Refresh _dedup_key after edits so future merges match the new property values
    new_key, _, _ = compute_dedup_key(updated["labels"], updated["properties"])
    if new_key:
        await run_query(
            "MATCH (n) WHERE elementId(n) = $id SET n._dedup_key = $key",
            {"id": request.id, "key": new_key},
        )
    else:
        await run_query(
            "MATCH (n) WHERE elementId(n) = $id REMOVE n._dedup_key",
            {"id": request.id},
        )
    return {"message": "Node updated successfully", "node": updated}

# Route to clone/duplicate (or copy to another graph) one or more nodes
@app.post("/clone-node")
async def clone_node(
    request: NodeCloneRequest,
    auth_ctx: dict = Depends(require_user),
):
    if not request.ids:
        raise HTTPException(status_code=400, detail="No node IDs provided")

    source_graph_id = str(request.graph_id)
    target_graph_id = str(request.target_graph_id).strip() if request.target_graph_id else source_graph_id
    is_cross_graph = target_graph_id != source_graph_id

    if is_cross_graph:
        query = """
        UNWIND $ids AS target_id
        MATCH (orig)
        WHERE NOT orig:GraphMeta
          AND elementId(orig) = target_id
          AND orig.user_id = $user_id
          AND orig.project_id = $project_id
          AND orig.graph_id = $graph_id
        CREATE (copy)
        SET copy = properties(orig)
        SET copy.uuid = randomUUID(),
            copy.graph_id = $target_graph_id
        WITH copy, orig
        CALL apoc.create.addLabels(copy, labels(orig)) YIELD node AS labeledCopy
        RETURN elementId(orig) AS orig_id,
               elementId(copy) AS id,
               labels(copy) AS labels,
               apoc.map.removeKeys(copy, ['user_id', 'graph_id', 'project_id', '_dedup_key']) AS properties
        """
    else:
        query = """
        UNWIND $ids AS target_id
        MATCH (orig)
        WHERE NOT orig:GraphMeta
          AND elementId(orig) = target_id
          AND orig.user_id = $user_id
          AND orig.project_id = $project_id
          AND orig.graph_id = $graph_id
        CREATE (copy)
        SET copy = properties(orig)
        REMOVE copy._dedup_key
        SET copy.uuid = randomUUID()
        SET copy.name = CASE WHEN orig.name IS NOT NULL THEN toString(orig.name) + ' (copy)' ELSE NULL END
        WITH copy, orig
        CALL apoc.create.addLabels(copy, labels(orig)) YIELD node AS labeledCopy
        RETURN elementId(orig) AS orig_id,
               elementId(copy) AS id,
               labels(copy) AS labels,
               apoc.map.removeKeys(copy, ['user_id', 'graph_id', 'project_id', '_dedup_key']) AS properties
        """

    result = await run_query(query, {
        "ids": request.ids,
        "user_id": str(auth_ctx["uid"]),
        "project_id": str(request.project_id),
        "graph_id": source_graph_id,
        "target_graph_id": target_graph_id,
    })
    if not result:
        raise HTTPException(status_code=404, detail="No matching nodes found to duplicate")

    cloned_nodes = [
        {
            "id": record["id"],
            "labels": record["labels"],
            "properties": record["properties"],
        }
        for record in result
    ]

    # When copying a set of nodes to another graph, copy relationships connecting them
    if is_cross_graph and len(result) > 1:
        id_map = {record["orig_id"]: record["id"] for record in result}
        rel_query = """
        UNWIND $orig_ids AS src_orig_id
        MATCH (a)-[r]->(b)
        WHERE elementId(a) = src_orig_id
          AND elementId(b) IN $orig_ids
        WITH a, r, b, $id_map[elementId(a)] AS new_a_id, $id_map[elementId(b)] AS new_b_id
        MATCH (na) WHERE elementId(na) = new_a_id
        MATCH (nb) WHERE elementId(nb) = new_b_id
        CALL apoc.merge.relationship(na, type(r), {}, properties(r), nb, {}) YIELD rel
        RETURN count(rel) AS rel_count
        """
        await run_query(rel_query, {
            "orig_ids": list(id_map.keys()),
            "id_map": id_map,
        })

    verb = "Copied" if is_cross_graph else "Duplicated"
    return {"message": f"{verb} {len(cloned_nodes)} node(s)", "nodes": cloned_nodes}

# Route to move one or more nodes to another graph in the same project
@app.post("/move-nodes")
async def move_nodes(
    request: NodeMoveRequest,
    auth_ctx: dict = Depends(require_user),
):
    if not request.ids:
        raise HTTPException(status_code=400, detail="No node IDs provided")
    target_graph_id = str(request.target_graph_id).strip()
    if not target_graph_id:
        raise HTTPException(status_code=400, detail="Target graph ID is required")
    if target_graph_id == str(request.graph_id):
        raise HTTPException(status_code=400, detail="Target graph must be different from current graph")

    query = """
    UNWIND $ids AS target_id
    MATCH (n)
    WHERE NOT n:GraphMeta
      AND elementId(n) = target_id
      AND n.user_id = $user_id
      AND n.project_id = $project_id
      AND n.graph_id = $graph_id
    SET n.graph_id = $target_graph_id
    RETURN elementId(n) AS id
    """
    result = await run_query(query, {
        "ids": request.ids,
        "user_id": str(auth_ctx["uid"]),
        "project_id": str(request.project_id),
        "graph_id": str(request.graph_id),
        "target_graph_id": target_graph_id,
    })
    moved_ids = [record["id"] for record in result]
    if not moved_ids:
        raise HTTPException(status_code=404, detail="No matching nodes found to move")
    return {"message": f"Moved {len(moved_ids)} node(s)", "moved_count": len(moved_ids), "ids": moved_ids}

# Route to delete a node
@app.delete("/delete-node")
async def delete_node(
    request: NodeDeleteRequest,
    auth_ctx: dict = Depends(require_user),
):
    query = """
    UNWIND $ids AS node_id
    MATCH (n)
    WHERE elementId(n) = node_id
    AND n.user_id = $user_id
    DETACH DELETE n
    """
    
    params = {
        "ids": request.ids,
        "user_id": str(auth_ctx["uid"]),
    }
    
    await run_query(query, params)
    return {"message": f"Successfully deleted {len(request.ids)} nodes"}

# Route to delete all nodes
@app.delete("/delete-all")
async def delete_all_nodes(
    request: BaseRequest = Body(...),
    auth_ctx: dict = Depends(require_user),
):
    query = "MATCH (n) WHERE NOT n:GraphMeta AND n.user_id = $user_id AND n.project_id = $project_id DETACH DELETE n"
    await run_query(query, {"user_id": str(auth_ctx["uid"]), "project_id": request.project_id})
    return {"message": "Nodes deleted successfully"}

@app.exception_handler(Exception)
def global_exception_handler(request: Request, exc: Exception):
    logger.exception(f"Unhandled error: {exc}")
    return JSONResponse(
        status_code=HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "success": False,
            "message": "There is a problem with our servers. Please try again later.",
            "code": "SERVER_ERROR"
        },
    )

@app.exception_handler(HTTPException)
def http_exception_handler(request: Request, exc: HTTPException):
    # If developer raises HTTPException(detail=...)
    if isinstance(exc.detail, dict):
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"success": False, "message": str(exc.detail)},
    )

# Run the FastAPI server
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=5500, reload=True)
