"""OpsMem's short-term memory: a belief graph about one incident, and the state machine that paces it."""

from dataclasses import asdict, dataclass, field

SYMPTOM, EVIDENCE, HYPOTHESIS = "Symptom", "Evidence", "Hypothesis"
NODE_TYPES = frozenset({SYMPTOM, EVIDENCE, HYPOTHESIS})
EDGE_TYPES = frozenset({"derive", "support", "refute", "refines"})

REPORT = "report"
"""The state machine's terminal state."""

GAP_DELTA = 0.3
MIN_SUPPORT = 3
MAX_STEPS = 2
"""Converge at GAP_DELTA with MIN_SUPPORT evidence nodes, or stop after MAX_STEPS rounds."""


@dataclass
class Node:
    type: str
    label: str
    score: float = 1.0
    attrs: dict = field(default_factory=dict)


@dataclass
class Edge:
    type: str
    attrs: dict = field(default_factory=dict)


@dataclass
class BeliefGraph:
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: dict[tuple[str, str], Edge] = field(default_factory=dict)
    next_index: int = 1
    belief: str = ""
    """The model's prose summary of the graph, regenerated after every update."""

    def add_node(self, node_type: str, label: str, score: float = 1.0, attrs: dict | None = None) -> str:
        if node_type not in NODE_TYPES:
            raise ValueError(f"node type must be one of {sorted(NODE_TYPES)}, got {node_type!r}")
        node_id = f"node-{self.next_index}"
        self.next_index += 1
        self.nodes[node_id] = Node(type=node_type, label=str(label), score=float(score), attrs=dict(attrs or {}))
        return node_id

    def add_edge(self, src: str, dst: str, edge_type: str) -> None:
        if edge_type not in EDGE_TYPES:
            raise ValueError(f"edge type must be one of {sorted(EDGE_TYPES)}, got {edge_type!r}")
        if src not in self.nodes or dst not in self.nodes:
            raise ValueError(f"cannot add an edge with an unknown node: {src} -> {dst}")
        self.edges[(src, dst)] = Edge(type=edge_type)

    def delete_level(self, level: int) -> None:
        doomed = {node_id for node_id, _score in self.ranked(level)}
        self.nodes = {node_id: node for node_id, node in self.nodes.items() if node_id not in doomed}
        self.edges = {ends: edge for ends, edge in self.edges.items() if not doomed.intersection(ends)}

    def ranked(self, level: object) -> list[tuple[str, float]]:
        """The hypotheses of one level, best first."""
        held = [
            (node_id, node.score)
            for node_id, node in self.nodes.items()
            if node.type == HYPOTHESIS and node.attrs.get("level") == level
        ]
        return sorted(held, key=lambda item: item[1], reverse=True)

    def incoming(self, node_id: str, relation: str, evidence_only: bool = False) -> int:
        """How many `relation` edges point at this node."""
        return sum(
            1
            for (src, dst), edge in self.edges.items()
            if dst == node_id and edge.type == relation and (not evidence_only or self.nodes[src].type == EVIDENCE)
        )

    def observables(self) -> list[str]:
        """The distinct symptom and evidence labels, which is what CMR matches against the LTM."""
        labels: list[str] = []
        for node in self.nodes.values():
            label = node.label.strip()
            if node.type in (SYMPTOM, EVIDENCE) and label and label not in labels:
                labels.append(label)
        return labels

    def description(self) -> dict:
        """The graph in the shape upstream's `to_dict` gives it, which is the shape prompts show."""
        return {
            "nodes": {node_id: asdict(node) for node_id, node in self.nodes.items()},
            "edges": [{"src": src, "dst": dst, **asdict(edge)} for (src, dst), edge in self.edges.items()],
            "start_symptom_id": None,
        }


@dataclass
class BeliefFsm:
    """Decides when the coordinator is asked to report or refine."""

    state: int | str = 1
    history: list[int | str] = field(default_factory=lambda: [1])
    stage_steps: dict[int, int] = field(default_factory=lambda: {1: 0})

    def set_state(self, new_state: int | str) -> None:
        if isinstance(new_state, int) and new_state >= 1:
            self.stage_steps.setdefault(new_state, 0)
        elif new_state != REPORT:
            raise ValueError(f"the state must be a positive level or {REPORT!r}, got {new_state!r}")
        self.state = new_state
        self.history.append(new_state)

    def tick_step(self) -> None:
        if isinstance(self.state, int):
            self.stage_steps[self.state] = self.stage_steps.get(self.state, 0) + 1

    def maybe_transit(self, graph: BeliefGraph) -> bool:
        """True when the coordinator should report or refine: on convergence, or on patience."""
        if self.state == REPORT:
            return True
        candidates = graph.ranked(self.state)
        if not candidates:
            self.set_state(REPORT)
            return True
        top_id, top_score = candidates[0]
        gap = top_score - candidates[1][1] if len(candidates) > 1 else top_score
        if gap >= GAP_DELTA and graph.incoming(top_id, "support", evidence_only=True) >= MIN_SUPPORT:
            return True
        return self.stage_steps.get(self.state, 0) >= MAX_STEPS


@dataclass
class ShortTermMemory:
    graph: BeliefGraph = field(default_factory=BeliefGraph)
    fsm: BeliefFsm = field(default_factory=BeliefFsm)
    snapshots: list[dict] = field(default_factory=list)
    """The graph after each update, which consolidation is handed."""
    symptom_id: str | None = None

    def ingest_nodes(self, symptom: str, evidence: list[str]) -> list[str]:
        """Start the graph from the alarm: one symptom and its isolated evidence."""
        self.symptom_id = self.graph.add_node(SYMPTOM, symptom)
        evidence_ids = [self.graph.add_node(EVIDENCE, item) for item in evidence]
        self._snapshot()
        return evidence_ids

    def ingest_hypotheses(self, evidence_ids: list[str], candidates: list[dict], edges: list[dict]) -> None:
        """Add the level-1 hypotheses."""
        aliases = {f"ev{index:03d}": node_id for index, node_id in enumerate(evidence_ids, start=1)}
        real_ids: dict[str, str] = {}
        for candidate in candidates:
            real_ids[candidate["id"]] = self.graph.add_node(
                HYPOTHESIS, candidate["label"], candidate["confidence"], {"why": candidate["why"], "level": 1}
            )
        for real_id in real_ids.values():
            self.graph.add_edge(self.symptom_id, real_id, "derive")
        for edge in edges:
            self.graph.add_edge(aliases.get(edge["src"], edge["src"]), real_ids[edge["dst"]], edge["relation"])
        self._snapshot()

    def apply_update(self, frontier: dict, edits: list[dict], nodes: list[dict], edges: list[dict]) -> None:
        """Apply the coordinator's graph edits after a round."""
        for edit in edits:
            node = self.graph.nodes.get(edit["node_id"])
            if node is not None:
                node.score = float(edit["confidence"])
                node.attrs["why"] = edit["why"]
        real_ids: dict[str, str] = {}
        for node in nodes:
            if node["node_type"] == EVIDENCE:
                real_ids[node["id"]] = self.graph.add_node(EVIDENCE, node["label"])
            elif node["node_type"] == HYPOTHESIS:
                attrs = {"why": node["why"], "level": frontier["level"]}
                real_ids[node["id"]] = self.graph.add_node(HYPOTHESIS, node["label"], node["confidence"], attrs)
                self.graph.add_edge(self.symptom_id, real_ids[node["id"]], "refines")
        self._snapshot()
        for edge in edges:
            self.graph.add_edge(
                real_ids.get(edge["src"], edge["src"]), real_ids.get(edge["dst"], edge["dst"]), edge["relation"]
            )

    def refine(self, frontier: dict, candidates: list[dict]) -> None:
        """Split the frontier into deeper hypotheses, and move the state machine down a level."""
        level = frontier["level"] + 1
        for candidate in candidates:
            node_id = self.graph.add_node(
                HYPOTHESIS, candidate["label"], candidate["confidence"], {"why": candidate["why"], "level": level}
            )
            self.graph.add_edge(frontier["node_id"], node_id, "refines")
        self.fsm.set_state(self.fsm.state + 1)
        self._snapshot()

    def frontier(self) -> dict:
        """The highest-scoring hypothesis at the current level, or {} when the level holds none."""
        ranked = self.graph.ranked(self.fsm.state)
        if not ranked:
            return {}
        node_id, score = ranked[0]
        node = self.graph.nodes[node_id]
        return {
            "node_id": node_id,
            "label": node.label,
            "why": node.attrs.get("why"),
            "score": score,
            "level": node.attrs.get("level"),
            "supports": self.graph.incoming(node_id, "support"),
            "refutes": self.graph.incoming(node_id, "refute"),
        }

    def runners_up(self, frontier: dict, limit: int = 2) -> list[dict]:
        """The next-best hypotheses at the frontier's level, best first."""
        ranked = self.graph.ranked(frontier.get("level"))
        return [
            {"node_id": node_id, "label": self.graph.nodes[node_id].label, "score": score}
            for node_id, score in ranked
            if node_id != frontier.get("node_id")
        ][:limit]

    def backtrack(self, frontier: dict) -> list[int]:
        """Delete the levels below an ancestor of `frontier` that is no longer the best at its level."""
        node_id, level = frontier.get("node_id"), frontier.get("level")
        if node_id not in self.graph.nodes or not isinstance(level, int):
            return []
        chain = {level: node_id}
        current, walked = node_id, {node_id}
        while True:
            parents = [
                src
                for (src, dst), edge in self.graph.edges.items()
                if dst == current and edge.type in ("derive", "refines")
            ]
            # The model may write `refines` edges of its own, and nothing stops it writing a cycle.
            if not parents or parents[0] in walked:
                break
            current = parents[0]
            walked.add(current)
            parent_level = self.graph.nodes[current].attrs.get("level")
            if isinstance(parent_level, int) and parent_level not in chain:
                chain[parent_level] = current
        demoted = next(
            (
                depth
                for depth in range(1, level + 1)
                if depth in chain and self.graph.ranked(depth)[0][0] != chain[depth]
            ),
            None,
        )
        if demoted is None:
            return []
        self.fsm.set_state(demoted)
        deleted = list(range(demoted + 1, level + 1))
        for depth in deleted:
            self.graph.delete_level(depth)
        return deleted

    def _snapshot(self) -> None:
        self.snapshots.append(self.graph.description())

    def to_dict(self) -> dict:
        return {
            "nodes": {node_id: asdict(node) for node_id, node in self.graph.nodes.items()},
            "edges": [{"src": src, "dst": dst, **asdict(edge)} for (src, dst), edge in self.graph.edges.items()],
            "next_index": self.graph.next_index,
            "belief": self.graph.belief,
            "state": self.fsm.state,
            "history": self.fsm.history,
            "stage_steps": {str(level): steps for level, steps in self.fsm.stage_steps.items()},
            "snapshots": self.snapshots,
            "symptom_id": self.symptom_id,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "ShortTermMemory":
        graph = BeliefGraph(
            nodes={node_id: Node(**node) for node_id, node in raw["nodes"].items()},
            edges={(edge["src"], edge["dst"]): Edge(type=edge["type"], attrs=edge["attrs"]) for edge in raw["edges"]},
            next_index=raw["next_index"],
            belief=raw["belief"],
        )
        fsm = BeliefFsm(
            state=raw["state"],
            history=list(raw["history"]),
            stage_steps={int(level): steps for level, steps in raw["stage_steps"].items()},
        )
        return cls(graph=graph, fsm=fsm, snapshots=list(raw["snapshots"]), symptom_id=raw["symptom_id"])
