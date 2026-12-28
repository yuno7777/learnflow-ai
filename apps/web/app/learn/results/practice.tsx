import * as React from "react";

import { Button, Progress } from "@/components/ui";
import { api, ApiError } from "@/lib/api";

type Item = { id: string; prompt: string; options: string[] };
type SetResponse = { review_misses: boolean; questions: Item[] };

export function Practice({ id, topics }: { id: string; topics: string[] }) {
  const path = `/api/v1/submissions/${id}/practice`;
  const [session, setSession] = React.useState<SetResponse | null>(null);
  const [queue, setQueue] = React.useState<Item[]>([]);
  const [choice, setChoice] = React.useState("");
  const [correct, setCorrect] = React.useState<boolean | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const current = queue[0];
  const total = session?.questions.length ?? 0;
  const finished = correct === true && queue.length === 1;
  const mastered = total - queue.length + Number(correct === true);

  function reset() {
    setChoice("");
    setCorrect(null);
    setError("");
  }

  async function start() {
    reset();
    setBusy(true);
    try {
      const data = await api.get<SetResponse>(path);
      setSession(data);
      setQueue(data.questions);
    } catch (cause) {
      setError(cause instanceof ApiError && cause.status === 404
        ? "Practice is no longer available for this result."
        : "Could not load practice. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  async function check() {
    if (!choice || busy || !current) return;
    setError("");
    setBusy(true);
    try {
      const result = await api.post<{ correct: boolean }>(path, {
        question_id: current.id, answer: choice,
      });
      setCorrect(result.correct);
    } catch {
      setError("Could not check your answer. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="space-y-3 border-t border-border pt-4" aria-label="Ungraded practice">
      {!session ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="secondary" loading={busy} onClick={start}>Start practice</Button>
          <span className="text-xs text-muted-foreground">Practice keeps your official score unchanged.</span>
        </div>
      ) : !current ? (
        <p role="status" className="text-sm">No multiple-choice or true/false questions to practice.</p>
      ) : (
        <>
          <div className="flex flex-wrap justify-between gap-2 text-sm">
            <h3 className="font-semibold">{session.review_misses ? "Review missed questions" : "Quick refresher"}</h3>
            <span>{mastered} of {total} mastered</span>
          </div>
          <Progress label="Practice progress" value={mastered / total} />
          {finished ? (
            <p role="status" className="text-sm text-success">Practice complete. You answered every practice question correctly.</p>
          ) : (
            <fieldset disabled={busy || correct !== null} className="min-w-0 space-y-2">
              <legend className="mb-2 break-words text-sm font-medium">{current.prompt}</legend>
              {current.options.map((option) => (
                <label key={option} className="flex items-start gap-2 rounded-md border border-border p-3 text-sm">
                  <input type="radio" name={id} className="mt-1" checked={choice === option}
                    onChange={() => { setChoice(option); setError(""); }} />
                  <span className="min-w-0 break-words">{option}</span>
                </label>
              ))}
            </fieldset>
          )}
          {correct !== null && !finished && (
            <div role="status" className="space-y-1 text-sm">
              <p>{correct ? "Correct." : "Try this again after reviewing the topic."}</p>
              {!correct && topics.length > 0 && (
                <p className="break-words text-xs text-muted-foreground">From your feedback · {topics.join(", ")}</p>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {finished ? (
              <Button variant="secondary" loading={busy} onClick={start}>Practice again</Button>
            ) : correct === null ? (
              <Button disabled={!choice} loading={busy} onClick={check}>Check answer</Button>
            ) : (
              <Button onClick={() => {
                setQueue(correct ? queue.slice(1) : [...queue.slice(1), current]);
                reset();
              }}>{queue.length === 1 ? "Try again" : "Next question"}</Button>
            )}
            <Button variant="ghost" disabled={busy} onClick={() => { setSession(null); setQueue([]); reset(); }}>
              Close practice
            </Button>
          </div>
        </>
      )}
      {error && <p className="text-sm" role="alert">{error}</p>}
    </section>
  );
}
