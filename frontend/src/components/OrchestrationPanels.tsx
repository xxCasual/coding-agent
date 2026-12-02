import { useEffect, useState } from "react";
import { changeMemory, listMemories, listSubtasks } from "../api";
import type { SpecialistReport, WorkspaceMemory } from "../types";

export function SpecialistPanel({ runId, revision, status, change }: {
  runId: string;
  revision?: string;
  status: string;
  change: number;
}) {
  const [items, setItems] = useState<SpecialistReport[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    void listSubtasks(runId, controller.signal).then(result => {
      if (!controller.signal.aborted && Array.isArray(result)) setItems(result);
    }).catch(() => {});
    return () => controller.abort();
  }, [runId, status, change]);
  if (!items.length) return null;
  return <section aria-label="专家子任务">
    <h3>专家子任务</h3>
    {items.map(item => <details key={item.subtask_id}>
      <summary>{item.role === "planner" ? "Planner" : "Explorer"} · {item.status} · {item.model_calls} 次模型调用</summary>
      <p className="metadata">依据版本 {item.based_on_revision}{revision && revision !== item.based_on_revision ? " · 工作区已有变动" : ""}</p>
      {item.error_code && <p className="error">{item.error_code}</p>}
      {item.report?.answer && <p>{item.report.answer}</p>}
      {!!item.report?.evidence?.length && <ul>{item.report.evidence.map((entry, index) =>
        <li key={index}>{entry.path}:{entry.start_line}–{entry.end_line} {entry.summary}</li>)}</ul>}
      {!!item.report?.steps?.length && <ol>{item.report.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>}
      {item.report?.validation?.map((command, index) => <pre key={index}>{command}</pre>)}
      {item.report?.external_refs?.filter(url => url.startsWith("https://")).map(url =>
        <p key={url}><a href={url} target="_blank" rel="noreferrer">{url}</a></p>)}
    </details>)}
  </section>;
}

export function WorkspaceMemoryPanel({ workspaceId }: { workspaceId: string }) {
  const [items, setItems] = useState<WorkspaceMemory[]>([]);
  const [state, setState] = useState("正在读取…");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    void listMemories(workspaceId, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setItems(result);
      setState(result.length ? "" : "还没有工作区记忆。");
    }).catch(() => { if (!controller.signal.aborted) setState("记忆读取失败。"); });
    return () => controller.abort();
  }, [workspaceId]);

  async function update(id: string, action: "confirm" | "reject" | "archive") {
    setSaving(true);
    try {
      const changed = await changeMemory(workspaceId, id, action);
      setItems(current => current.map(item => item.memory_id === id ? changed : item));
      setState("");
    } catch {
      setState("记忆更新失败。");
    } finally {
      setSaving(false);
    }
  }

  return <section aria-label="工作区记忆列表">
    {state && <p role="status">{state}</p>}
    {items.map(item => <details key={item.memory_id}>
      <summary>{item.name}</summary>
      <small>{item.memory_type} · {item.status} · {item.trust}</small>
      <p>{item.content}</p>
      <p className="metadata">{item.source}{item.source_run_id ? ` · ${item.source_run_id}` : ""}</p>
      <button className="secondary" disabled={saving || item.trust === "user_confirmed"} onClick={() => void update(item.memory_id, "confirm")}>确认</button>
      <button className="secondary" disabled={saving || item.status !== "active"} onClick={() => void update(item.memory_id, "archive")}>归档</button>
    </details>)}
  </section>;
}
