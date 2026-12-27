import { useQuery } from "@tanstack/react-query";
import { ArrowRight, BookOpen, CheckCircle2, ChevronRight, Search } from "lucide-react";
import Link from "next/link";
import * as React from "react";

import { Button, Card, Input, Progress, cn } from "@/components/ui";
import { api } from "@/lib/api";
import { percent } from "@/lib/format";
import type { CourseDetail, Enrollment, Lesson } from "@/lib/types";

import { LearningPath, type PathAssessment } from "./learning-path";

function status(course: Enrollment) {
  if (course.completed_at || course.status === "completed" || course.progress >= 1) return "Completed";
  return course.progress > 0 ? "In progress" : "Not started";
}

function NextLesson({ course, remaining, total }: { course: Enrollment; remaining: Lesson[]; total: number }) {
  const next = remaining[0];
  const path = `/learn/courses/${course.course_id}`;
  const started = course.progress > 0;

  return (
    <section className="flex items-center justify-between gap-4 rounded-2xl border border-primary/20 bg-primary/5 p-5 sm:p-8">
      <div className="min-w-0">
        <p className="flex items-center gap-2 text-xs font-semibold text-primary">
          <BookOpen size={16} aria-hidden /> {started ? "Continue learning" : "Start learning"}
        </p>
        <h2 className="mt-3 break-words text-xl font-semibold tracking-tight sm:text-2xl">
          {course.course_title ?? "Course"}
        </h2>
        {next && (
          <p className="mt-2 break-words text-sm">
            {next.title}
            {next.estimated_minutes ? <span className="text-muted-foreground"> · {next.estimated_minutes} min</span> : null}
          </p>
        )}
        <Link
          href={next ? `${path}?lesson=${encodeURIComponent(next.id)}` : path}
          className="mt-5 inline-flex min-h-10 items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground hover:bg-primary/90"
        >
          {next ? (started ? "Resume lesson" : "Start lesson") : "Open course"}
          <ArrowRight aria-hidden size={16} />
        </Link>
      </div>
      <div className="shrink-0 text-center sm:mx-6">
        <div className="relative grid size-20 place-items-center sm:size-32">
          <svg aria-hidden viewBox="0 0 100 100" className="absolute inset-0 -rotate-90 fill-none stroke-current text-primary" strokeWidth="7">
            <circle cx="50" cy="50" r="45" opacity="0.14" />
            <circle cx="50" cy="50" r="45" pathLength="100" strokeLinecap="round" strokeDasharray={`${course.progress * 100} 100`} />
          </svg>
          <span className="tabular text-lg font-semibold tracking-tight sm:text-3xl">
            {percent(course.progress, 0)}<span className="sr-only"> complete</span>
          </span>
        </div>
        {total > 0 && (
          <p className="mt-2 text-xs text-muted-foreground">
            {total - remaining.length} of {total} lessons
          </p>
        )}
      </div>
    </section>
  );
}

export function CourseLibrary({ courses, quizzes }: { courses: Enrollment[]; quizzes: PathAssessment[] }) {
  const [filter, setFilter] = React.useState("All");
  const [search, setSearch] = React.useState("");
  const pending = courses.filter((course) => status(course) !== "Completed");
  const next = pending.sort((a, b) => b.progress - a.progress)[0];
  const { data } = useQuery({
    queryKey: ["course", next?.course_id],
    enabled: Boolean(next),
    queryFn: () => api.get<CourseDetail>(`/api/v1/courses/${next.course_id}`),
  });
  const completed = new Set(next?.completed_lesson_ids);
  const lessons = data?.modules.flatMap((module) => module.lessons) ?? [];
  const remaining = lessons.filter((lesson) => !completed.has(lesson.id));
  const visible = courses.filter((course) =>
    (filter === "All" || status(course) === filter) &&
    (course.course_title ?? "Course").toLowerCase().includes(search.trim().toLowerCase()),
  );

  return (
    <>
      {next ? (
        <NextLesson course={next} remaining={remaining} total={lessons.length} />
      ) : (
        <div className="flex items-center gap-3 rounded-xl border border-success/25 bg-success/5 p-5">
          <CheckCircle2 aria-hidden className="shrink-0 text-success" />
          <div>
            <h2 className="font-semibold">All courses complete</h2>
            <p className="text-sm text-muted-foreground">Revisit any course below to review your lessons.</p>
          </div>
        </div>
      )}
      <LearningPath pending={pending} quizzes={quizzes} upcoming={remaining.slice(1, 3)} />
      {(courses.length > 1 || !next) && (
        <section aria-labelledby="courses-heading" className="mt-7 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="courses-heading" className="font-semibold">My courses</h2>
            <span className="text-xs text-muted-foreground">{courses.length - pending.length} of {courses.length} complete</span>
          </div>
          {courses.length > 1 && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap gap-1 rounded-lg bg-muted p-1" role="group" aria-label="Course status">
                {["All", "Not started", "In progress", "Completed"].map((label) => (
                  <button
                    key={label}
                    aria-pressed={filter === label}
                    onClick={() => setFilter(label)}
                    className={cn("rounded-md px-2 py-2 text-xs sm:px-3", filter === label
                      ? "bg-background font-semibold shadow-sm"
                      : "text-muted-foreground hover:text-foreground")}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="relative w-full sm:w-56">
                <Search aria-hidden size={16} className="absolute left-3 top-2.5 text-muted-foreground" />
                <Input type="search" aria-label="Search courses" placeholder="Search courses" className="pl-9"
                  value={search} onChange={(event) => setSearch(event.target.value)} />
              </div>
            </div>
          )}
          <Card>
            <p className="sr-only" role="status">{visible.length} courses shown</p>
            {visible.length === 0 ? (
              <div className="space-y-3 p-6 text-center text-sm">
                <p>No courses match these filters.</p>
                <Button variant="secondary" onClick={() => { setSearch(""); setFilter("All"); }}>Reset filters</Button>
              </div>
            ) : (
              <ul className="divide-y divide-border">
                {visible.map((course) => (
                  <li key={course.id}>
                    <Link className="flex items-center gap-4 p-4 hover:bg-muted/50" href={`/learn/courses/${course.course_id}`}>
                      <div className="min-w-0 flex-1">
                        <p className="break-words text-sm font-medium">{course.course_title ?? "Course"}</p>
                        <p className="mt-1 text-xs text-muted-foreground">{status(course)}</p>
                      </div>
                      <div className="w-24 sm:w-48">
                        <Progress value={course.progress} label={`${course.course_title} progress`} />
                      </div>
                      <ChevronRight size={16} aria-hidden className="text-muted-foreground" />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </section>
      )}
    </>
  );
}
