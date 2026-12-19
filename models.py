from pydantic import BaseModel
from uuid import UUID
from typing import List, Any

class BaseRequest(BaseModel):
    user_id: str
    project_id: str
    graph_id: str

class NodePayload(BaseModel):
    labels: list[str]
    properties: dict[str, Any]
    # source_node_id: str

class NodeCreateRequest(BaseRequest):
    nodes: List[NodePayload]

class NodePair(BaseModel):
    from_node: str
    to_node: str

class RelationshipCreateRequest(BaseRequest):
    pairs: List[NodePair]
    relationship: str

class NodeUpdateRequest(BaseRequest):
    id: UUID
    updates: dict

class NodeDeleteRequest(BaseRequest):
    ids: List[str]