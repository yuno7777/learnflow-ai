"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import * as React from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { PageHeader } from "@/components/shell";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  ErrorState,
  Metric,
  Select,
  Skeleton,
  StatusBadge,
  Table,
  Td,
  Th,
} from "@/components/ui";
import { api } from "@/lib/api";
import { compactNumber, currency, dateTime, duration, number, percent } from "@/lib/format";
import type {
  Course,
  Execution,
  Overview,
  Page,
  Timeseries,
  WorkflowStats,
  Workspace,
} from "@/lib/types";

import { LearningSnapshot, dailyCsv, rangeStart } from "./learning-snapshot";

const metrics = {
  submissions: "Assessment submissions",
  ai_requests: "AI requests",
  tokens: "Tokens used",
  cost: "Model cost (USD)",
  executions: "Workflow runs",
};

const RANGES = [
  { days: 7, label: "Last 7 days" },
  { days: 30, label: "Last 30 days" },
  { days: 90, label: "Last 90 days" },
] as const;

export default function DashboardPage() {
  // The overview endpoint already accepts these; the page used to ignore them and always
  // report an unfiltered last-30-days.
  const [metric, setMetric] = React.useState<keyof typeof metrics>("submissions");
  const [days, setDays] = React.useState(30);
  const [workspaceId, setWorkspaceId] = React.useState("");
  const [courseId, setCourseId] = React.useState("");

  const workspaces = useQuery({
    queryKey: ["workspaces"],
    queryFn: () => api.get<Page<Workspace>>("/api/v1/workspaces", { limit: 100 }),
  });
  const courses = useQuery({
    queryKey: ["courses", "filter"],
    queryFn: () => api.get<Page<Course>>("/api/v1/courses", { limit: 100 }),
  });

  const overview = useQuery({
    queryKey: ["analytics", "overview", days, workspaceId, courseId],
    queryFn: () =>
      api.get<Overview>("/api/v1/analytics/overview", {
        date_from: rangeStart(days),
        workspace_id: workspaceId || undefined,
        course_id: courseId || undefined,
      }),
  });
  const series = useQuery({
    queryKey: ["analytics", "timeseries", metric, days],
    queryFn: () =>
      api.get<Timeseries>("/api/v1/analytics/timeseries", { metric, days }),
  });
  const executions = useQuery({
    queryKey: ["executions", "recent"],
    queryFn: () => api.get<{ items: Execution[] }>("/api/v1/executions", { limit: 8 }),
    refetchInterval: 15_000,
  });
  const workflows = useQuery({
    queryKey: ["analytics", "workflows"],
    queryFn: () => api.get<WorkflowStats[]>("/api/v1/analytics/workflows"),
  });

  const data = overview.data;

  return (
    <>
      <PageHeader title="Overview" description="Track learning progress and organization activity." />
      <section aria-labelledby="learning-heading">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h2 id="learning-heading" className="font-semibold">Learning progress</h2>
          <div className="flex w-full min-w-0 flex-wrap items-center gap-2 sm:w-auto">
            <Select aria-label="Workspace" className="min-w-0 flex-1 sm:max-w-48"
              value={workspaceId} onChange={(event) => setWorkspaceId(event.target.value)}>
              <option value="">All workspaces</option>
              {workspaces.data?.items.map((workspace) => (
                <option key={workspace.id} value={workspace.id}>{workspace.name}</option>
              ))}
            </Select>
            <Select aria-label="Course" className="min-w-0 flex-1 sm:max-w-64"
              value={courseId} onChange={(event) => setCourseId(event.target.value)}>
              <option value="">All courses</option>
              {courses.data?.items.map((course) => (
                <option key={course.id} value={course.id}>{course.title}</option>
              ))}
            </Select>
            {(workspaceId || courseId) && (
              <button type="button" className="text-xs font-medium text-primary hover:underline"
                onClick={() => { setWorkspaceId(""); setCourseId(""); }}>
                Clear filters
              </button>
            )}
          </div>
        </div>
        {overview.error ? (
          <ErrorState error={overview.error} retry={() => overview.refetch()} />
        ) : data ? <LearningSnapshot data={data} /> : <Skeleton className="h-36" />}
      </section>

      <div className="mb-3 mt-7 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-semibold">Organization activity</h2>
          <p className="text-xs text-muted-foreground">Across all workspaces and courses</p>
        </div>
        <Select aria-label="Date range" value={days} onChange={(event) => setDays(Number(event.target.value))}>
          {RANGES.map((range) => <option key={range.days} value={range.days}>{range.label}</option>)}
        </Select>
      </div>
      {data?.includes_demo_data && (
        <p className="mb-3 text-xs text-muted-foreground">
          AI usage includes demo history. <Link href="/dashboard/usage" className="text-primary hover:underline">Review usage</Link>
        </p>
      )}
      {!overview.error && (
        <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
          <Metric label="Open tickets" value={number(data?.open_support_tickets)} hint="Currently unresolved" loading={overview.isLoading} />
          <Metric
            label={`AI requests (${days}d)`}
            value={compactNumber(data?.ai_requests)}
            hint={`${compactNumber(data?.tokens_consumed)} tokens`}
            loading={overview.isLoading}
          />
          <Metric
            label="Estimated model cost"
            value={currency(data?.estimated_cost_usd)}
            hint={`Last ${days} days`}
            loading={overview.isLoading}
          />
          <Metric
            label="Workflow success"
            value={percent(data?.workflow_success_rate)}
            hint={`${percent(data?.workflow_failure_rate)} failed · avg ${duration(
              data?.average_workflow_duration_ms,
            )}`}
            loading={overview.isLoading}
          />
        </div>
      )}

      <div className="mt-4 grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-2">
            <Select aria-label="Daily metric" className="max-w-full" value={metric}
              onChange={(event) => setMetric(event.target.value as keyof typeof metrics)}>
              {Object.entries(metrics).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </Select>
            {series.data?.points.length ? (
              <a className="text-xs font-medium text-primary hover:underline"
                download={`${metric}-${days}d.csv`}
                href={`data:text/csv;charset=utf-8,${encodeURIComponent(dailyCsv(metric, series.data.points))}`}>
                Download CSV
              </a>
            ) : null}
          </CardHeader>
          <CardContent>
            {series.error ? <ErrorState error={series.error} retry={() => series.refetch()} /> : series.isLoading ? (
              <Skeleton className="h-56" />
            ) : !series.data?.points.length ? (
              <EmptyState
                title="No activity in this period"
                description="Try another metric or a longer date range."
              />
            ) : (
              <div className="h-56">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart accessibilityLayer data={series.data.points} margin={{ top: 4, right: 8, bottom: 0, left: -20 }}>
                    <defs>
                      <linearGradient id="requests" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor="hsl(var(--primary))" stopOpacity={0.35} />
                        <stop offset="100%" stopColor="hsl(var(--primary))" stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="3 3" vertical={false} />
                    <XAxis
                      dataKey="date"
                      tick={{ fontSize: 10 }}
                      stroke="hsl(var(--muted-foreground))"
                      tickFormatter={(value: string) => value.slice(5)}
                    />
                    <YAxis tick={{ fontSize: 10 }} stroke="hsl(var(--muted-foreground))" allowDecimals={metric === "cost"} />
                    <Tooltip
                      formatter={(value) => metric === "cost" ? currency(Number(value), 6) : number(Number(value))}
                      contentStyle={{
                        background: "hsl(var(--card))",
                        border: "1px solid hsl(var(--border))",
                        borderRadius: 6,
                        fontSize: 12,
                      }}
                    />
                    <Area
                      type="linear"
                      dataKey="value"
                      name={metrics[metric]}
                      stroke="hsl(var(--primary))"
                      fill="url(#requests)"
                      strokeWidth={2}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Response times</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <LatencyRow label="Model response" value={data?.llm_response_latency_ms} />
            <LatencyRow label="Knowledge search" value={data?.rag_retrieval_latency_ms} />
            <LatencyRow label="Workflow run" value={data?.average_workflow_duration_ms} />
            <Link className="flex items-center justify-between border-t border-border pt-3 text-sm text-primary hover:underline" href="/dashboard/documents">
              Indexed documents <span>{number(data?.documents_indexed)}</span>
            </Link>
            <p className="pt-2 text-2xs text-muted-foreground">
              Averages over the last {days} days of recorded calls.
            </p>
          </CardContent>
        </Card>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex-row items-center justify-between">
            <CardTitle>Recent workflow runs</CardTitle>
            <Link href="/dashboard/executions" className="text-xs text-primary hover:underline">
              View all
            </Link>
          </CardHeader>
          <CardContent className="p-0">
            {executions.isLoading ? (
              <div className="space-y-2 p-4">
                <Skeleton />
                <Skeleton />
                <Skeleton />
              </div>
            ) : !executions.data?.items.length ? (
              <div className="p-4">
                <EmptyState
                  title="No runs yet"
                  description="Add a learner or trigger a workflow to see executions here."
                />
              </div>
            ) : (
              <Table>
                <thead>
                  <tr>
                    <Th>Workflow</Th>
                    <Th>Status</Th>
                    <Th>Duration</Th>
                    <Th>Started</Th>
                  </tr>
                </thead>
                <tbody>
                  {executions.data.items.map((execution) => (
                    <tr key={execution.id} className="hover:bg-muted/50">
                      <Td>
                        <Link
                          href={`/dashboard/executions/${execution.id}`}
                          className="text-primary hover:underline"
                        >
                          {execution.workflow_name ?? execution.workflow_id.slice(0, 8)}
                        </Link>
                      </Td>
                      <Td>
                        <StatusBadge status={execution.status} />
                      </Td>
                      <Td className="text-muted-foreground">{duration(execution.duration_ms)}</Td>
                      <Td className="text-muted-foreground">{dateTime(execution.created_at)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Workflow reliability</CardTitle>
          </CardHeader>
          <CardContent className="p-0">
            {workflows.isLoading ? (
              <div className="space-y-2 p-4">
                <Skeleton />
                <Skeleton />
              </div>
            ) : !workflows.data?.length ? (
              <div className="p-4">
                <EmptyState
                  title="No workflows configured"
                  description="Create one from a template on the Workflows page."
                />
              </div>
            ) : (
              <Table>
                <thead>
                  <tr>
                    <Th>Workflow</Th>
                    <Th className="text-right">Runs</Th>
                    <Th className="text-right">Success</Th>
                    <Th className="text-right">Avg</Th>
                  </tr>
                </thead>
                <tbody>
                  {workflows.data.map((row) => (
                    <tr key={row.workflow_id} className="hover:bg-muted/50">
                      <Td>{row.name}</Td>
                      <Td className="text-right tabular">{row.total}</Td>
                      <Td className="text-right tabular">
                        {row.total ? percent(row.success_rate, 0) : "—"}
                      </Td>
                      <Td className="text-right tabular text-muted-foreground">
                        {duration(row.avg_duration_ms)}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            )}
          </CardContent>
        </Card>
      </div>
    </>
  );
}

function LatencyRow({ label, value }: { label: string; value: number | null | undefined }) {
  return (
    <div className="flex items-center justify-between text-sm">
      <span className="text-muted-foreground">{label}</span>
      <span className="tabular font-medium">{duration(value)}</span>
    </div>
  );
}
