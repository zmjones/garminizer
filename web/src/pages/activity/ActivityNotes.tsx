/** Activity-linked & same-day training notes with inline create, edit, and delete. */
import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/api/client";
import { Card } from "@/components/ui";
import { fmtDate } from "@/lib/format";
import type { Detail } from "./streams";

export function ActivityNotes({ d }: { d: Detail }) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [category, setCategory] = useState<"cycling" | "lifting" | "general">(
    d.sport_group === "strength" ? "lifting" : "cycling",
  );

  const q = api.useQuery("get", "/api/notes", {
    params: {
      query: { activity_id: d.activity_id, include_same_day: true, limit: 20 },
    },
  });

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["get", "/api/notes"] });
  };

  const createMut = api.useMutation("post", "/api/notes", {
    onSuccess: () => {
      setAdding(false);
      setTitle("");
      setBody("");
      invalidate();
    },
  });

  const updateMut = api.useMutation("patch", "/api/notes/{note_id}", {
    onSuccess: () => {
      setEditingId(null);
      setTitle("");
      setBody("");
      invalidate();
    },
  });

  const deleteMut = api.useMutation("delete", "/api/notes/{note_id}", {
    onSuccess: () => invalidate(),
  });

  const dayStr = d.start_time_local.slice(0, 10);
  const notes = q.data ?? [];

  const handleSaveNew = () => {
    if (!body.trim()) return;
    createMut.mutate({
      body: {
        day: dayStr,
        activity_id: d.activity_id,
        category,
        title: title.trim() || null,
        body: body.trim(),
      },
    });
  };

  const handleSaveEdit = (noteId: number) => {
    if (!body.trim()) return;
    updateMut.mutate({
      params: { path: { note_id: noteId } },
      body: {
        title: title.trim() || null,
        body: body.trim(),
        category,
      },
    });
  };

  return (
    <Card
      title="Notes"
      subtitle="Linked notes & same-day training context"
      actions={
        !adding && editingId == null ? (
          <button
            type="button"
            onClick={() => {
              setAdding(true);
              setTitle(d.name ?? "");
              setBody("");
              setCategory(d.sport_group === "strength" ? "lifting" : "cycling");
            }}
            className="rounded-control border border-line bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface"
          >
            + Add note
          </button>
        ) : undefined
      }
    >
      {adding && (
        <div className="mb-3 flex flex-col gap-2 rounded-card border border-line bg-surface-2 p-3">
          <div className="flex gap-2">
            <input
              type="text"
              placeholder="Title (optional)"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="flex-1 rounded-control border border-line bg-surface px-2.5 py-1 text-xs text-ink"
            />
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value as "cycling" | "lifting" | "general")}
              className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink"
            >
              <option value="cycling">Cycling</option>
              <option value="lifting">Lifting</option>
              <option value="general">General</option>
            </select>
          </div>
          <textarea
            rows={4}
            placeholder="Race tactics, gearing, bike fit, soreness, sets/reps..."
            value={body}
            onChange={(e) => setBody(e.target.value)}
            className="w-full rounded-control border border-line bg-surface p-2 text-xs text-ink"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setAdding(false)}
              className="rounded-control border border-line px-2.5 py-1 text-xs text-ink-2 hover:text-ink"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={createMut.isPending || !body.trim()}
              onClick={handleSaveNew}
              className="rounded-control bg-ink px-2.5 py-1 text-xs font-medium text-surface disabled:opacity-50"
            >
              {createMut.isPending ? "Saving..." : "Save note"}
            </button>
          </div>
        </div>
      )}

      {notes.length === 0 && !adding ? (
        <p className="text-xs text-ink-3">
          No notes attached yet. Add race tactics, gearing, fit, or lifting context.
        </p>
      ) : (
        <div className="flex flex-col gap-3">
          {notes.map((n) => {
            const isEditing = editingId === n.note_id;
            const sameDayOnly = n.activity_id !== d.activity_id;
            return (
              <div
                key={n.note_id}
                className="rounded-card border border-line bg-surface-2 p-3 text-xs"
              >
                {isEditing ? (
                  <div className="flex flex-col gap-2">
                    <div className="flex gap-2">
                      <input
                        type="text"
                        value={title}
                        onChange={(e) => setTitle(e.target.value)}
                        className="flex-1 rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink"
                      />
                      <select
                        value={category}
                        onChange={(e) =>
                          setCategory(e.target.value as "cycling" | "lifting" | "general")
                        }
                        className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink"
                      >
                        <option value="cycling">Cycling</option>
                        <option value="lifting">Lifting</option>
                        <option value="general">General</option>
                      </select>
                    </div>
                    <textarea
                      rows={5}
                      value={body}
                      onChange={(e) => setBody(e.target.value)}
                      className="w-full rounded-control border border-line bg-surface p-2 text-xs text-ink"
                    />
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setEditingId(null)}
                        className="rounded-control border border-line px-2 py-0.5 text-ink-2"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        disabled={updateMut.isPending || !body.trim()}
                        onClick={() => handleSaveEdit(n.note_id)}
                        className="rounded-control bg-ink px-2 py-0.5 font-medium text-surface"
                      >
                        Save
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="mb-1.5 flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded-pill bg-surface px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-ink-2">
                          {n.category}
                        </span>
                        {n.title && <span className="font-semibold text-ink">{n.title}</span>}
                        {sameDayOnly && (
                          <span className="text-[10px] text-ink-3">
                            same day ({fmtDate(n.day)})
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-2 text-[11px] text-ink-3">
                        <button
                          type="button"
                          onClick={() => {
                            setEditingId(n.note_id);
                            setAdding(false);
                            setTitle(n.title ?? "");
                            setBody(n.body);
                            setCategory(n.category);
                          }}
                          className="hover:text-ink"
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            deleteMut.mutate({ params: { path: { note_id: n.note_id } } })
                          }
                          className="hover:text-ink"
                        >
                          Delete
                        </button>
                      </div>
                    </div>
                    <p className="whitespace-pre-wrap leading-relaxed text-ink-2">{n.body}</p>
                  </>
                )}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}
