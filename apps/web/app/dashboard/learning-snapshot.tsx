import { Card, Metric } from "@/components/ui";
import { number, percent } from "@/lib/format";
import type { Overview, TimeseriesPoint } from "@/lib/types";

type Snapshot = Pick<Overview,
  "enrollment_count" | "completed_count" | "in_progress_count" | "not_started_count" |
  "inactive_count" | "total_learners" | "active_learners" | "average_assessment_score"
>;

export function rangeStart(days: number, now = new Date()) {
  const start = new Date(now);
  start.setUTCHours(0, 0, 0, 0);
  start.setUTCDate(start.getUTCDate() - days + 1);
  return start.toISOString();
}

export function dailyCsv(metric: string, points: TimeseriesPoint[]) {
  return [`date,${metric}`, ...points.map(({ date, value }) => `${date},${value}`), ""].join("\r\n");
}

export function LearningSnapshot({ data }: { data: Snapshot }) {
  const total = data.enrollment_count;
  const quiet = data.inactive_count;
  const stages = [
    ["Completed", data.completed_count, "bg-success"],
    ["In progress", data.in_progress_count, "bg-primary"],
    ["Not started", data.not_started_count, "bg-muted-foreground/50"],
  ] as const;
  return (
    <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <Card className="col-span-2 flex flex-col justify-center gap-3 p-5">
        {total ? (
          <>
            <div className="flex flex-wrap items-baseline gap-x-3">
              <span className="tabular text-3xl font-semibold tracking-tight">
                {percent(data.completed_count / total, 0)}
              </span>
              <span className="text-sm text-muted-foreground">
                {number(data.completed_count)} of {number(total)} enrollments complete
              </span>
            </div>
            <div aria-hidden className="flex h-3 overflow-hidden rounded-full">
              {stages.map(([label, count, color]) => (
                <div key={label} className={color} style={{ width: `${count * 100 / total}%` }} />
              ))}
            </div>
            <ul className="flex flex-wrap gap-x-4 gap-y-2 text-xs">
              {stages.map(([label, count, color]) => (
                <li key={label} className="flex items-center gap-1.5">
                  <span aria-hidden className={`size-2 rounded-full ${color}`} />
                  {label} <strong className="tabular">{number(count)}</strong>
                </li>
              ))}
            </ul>
          </>
        ) : <p className="text-sm text-muted-foreground">No enrollments in this selection</p>}
      </Card>
      <Metric label="Learners" value={number(data.total_learners)}
        hint={`${number(data.active_learners)} active in 14 days`} />
      <Metric label="Average score" value={data.average_assessment_score == null ? "—" : `${data.average_assessment_score}%`}
        hint="Graded submissions" />
      {quiet > 0 && (
        <p className="col-span-full rounded-lg border border-primary/20 bg-primary/5 px-4 py-3 text-sm">
          {number(quiet)} {quiet === 1 ? "learner has" : "learners have"} unfinished coursework and no activity in the last 14 days.
        </p>
      )}
    </div>
  );
}
