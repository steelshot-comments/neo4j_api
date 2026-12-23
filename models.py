from pydantic import BaseModel
from uuid import UUID
from typing import List, Any, Optional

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
    id: str
    updates: dict[str, Any]

class NodeDeleteRequest(BaseRequest):
    ids: List[str]

class NodeCloneRequest(BaseRequest):
    ids: List[str]
    target_graph_id: Optional[str] = None

class NodeMoveRequest(BaseRequest):
    ids: List[str]
    target_graph_id: str

class GraphCreateRequest(BaseModel):
    user_id: str
    project_id: str
    name: str