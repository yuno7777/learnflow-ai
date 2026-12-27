"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import * as React from "react";
import { toast } from "sonner";

import {
  Badge,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  ErrorState,
  Progress,
  Skeleton,
} from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import type { CourseDetail, Enrollment, LearnerDetail, Lesson, Me } from "@/lib/types";

export default function LessonReaderPage() {
  return (
    <React.Suspense fallback={<Skeleton className="h-40" />}>
      <LessonReader />
    </React.Suspense>
  );
}

function LessonReader() {
  const { id } = useParams<{ id: string }>();
  const lessonId = useSearchParams().get("lesson");
  return <CourseReader key={`${id}:${lessonId}`} id={id} lessonId={lessonId} />;
}

function CourseReader({ id, lessonId }: { id: string; lessonId: string | null }) {
  const queryClient = useQueryClient();
  const [openLesson, setOpenLesson] = React.useState(lessonId);
  const target = React.useRef<HTMLButtonElement>(null);

  const me = useQuery({ queryKey: ["me"], queryFn: () => api.get<Me>("/api/v1/auth/me") });
  const learnerId = me.data?.learner_id;

  const course = useQuery({
    queryKey: ["course", id],
    queryFn: () => api.get<CourseDetail>(`/api/v1/courses/${id}`),
  });
  const learner = useQuery({
    queryKey: ["learner", learnerId],
    queryFn: () => api.get<LearnerDetail>(`/api/v1/learners/${learnerId}`),
    enabled: Boolean(learnerId),
  });

  const enrollment = learner.data?.enrollments.find((e) => e.course_id === id);
  const ready = Boolean(course.data);
  React.useEffect(() => {
    if (ready && target.current) {
      target.current.focus({ preventScroll: true });
      target.current.scrollIntoView?.({ block: "center" });
    }
  }, [ready]);

  // completed_lesson_ids rides along on the enrolment the learner detail endpoint returns.
  const completed = React.useMemo(
    () => new Set(enrollment?.completed_lesson_ids ?? []),
    [enrollment],
  );

  const mark = useMutation({
    mutationFn: ({ lessonId, done }: { lessonId: string; done: boolean }) =>
      api.post<Enrollment>(
        `/api/v1/learners/${learnerId}/progress`,
        { lesson_id: lessonId, completed: done },
        { course_id: id },
      ),
    onSuccess: (updated) => {
      if (updated.completed_at) toast.success("Course complete. Nice work.");
      void queryClient.invalidateQueries({ queryKey: ["learner", learnerId] });
    },
    onError: (error) =>
      toast.error(error instanceof ApiError ? error.message : "Could not save progress"),
  });

  if (course.error) return <ErrorState error={course.error} retry={() => course.refetch()} />;
  if (course.isLoading || !course.data) {
    return (
      <div className="space-y-3">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-40" />
      </div>
    );
  }

  const data = course.data;
  const totalLessons = data.modules.reduce((n, m) => n + m.lessons.length, 0);
  const eligible = enrollment?.status === "completed" && enrollment.completed_at &&
    enrollment.progress === 1 && totalLessons > 0 && completed.size === totalLessons &&
    data.modules.every((module) => module.lessons.every((lesson) => completed.has(lesson.id)));

  return (
    <>
      <Link href="/learn" className="text-xs text-primary hover:underline">
        ← My learning
      </Link>
      <h1 className="mt-3 text-xl font-semibold tracking-tight">{data.title}</h1>
      {data.description && (
        <p className="mt-1 text-sm text-muted-foreground">{data.description}</p>
      )}

      <Card className="mt-4">
        <CardContent className="space-y-2">
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted-foreground">
              {completed.size} of {totalLessons} lessons complete
            </span>
            {eligible && <Badge tone="success">completed</Badge>}
          </div>
          <Progress value={enrollment?.progress ?? 0} label="course progress" />
          {eligible && (
            <Link
              href={`/learn/courses/${id}/certificate`}
              className="inline-flex rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground hover:bg-primary/90"
            >
              View certificate
            </Link>
          )}
        </CardContent>
      </Card>

      <div className="mt-4 space-y-4">
        {data.modules.map((module) => (
          <Card key={module.id}>
            <CardHeader>
              <CardTitle>
                {module.position + 1}. {module.title}
              </CardTitle>
              {module.summary && (
                <p className="text-2xs text-muted-foreground">{module.summary}</p>
              )}
            </CardHeader>
            <CardContent className="p-0">
              <ul className="divide-y divide-border">
                {module.lessons.map((lesson: Lesson) => {
                  const done = completed.has(lesson.id);
                  const open = openLesson === lesson.id;
                  return (
                    <li key={lesson.id} className="px-4 py-3">
                      <div className="flex items-start gap-3">
                        <input
                          type="checkbox"
                          className="mt-1"
                          checked={done}
                          disabled={mark.isPending || !learnerId}
                          aria-label={`Mark "${lesson.title}" complete`}
                          onChange={(event) =>
                            mark.mutate({ lessonId: lesson.id, done: event.target.checked })
                          }
                        />
                        <div className="min-w-0 flex-1">
                          <button
                            ref={lesson.id === lessonId ? target : undefined}
                            className="text-left text-sm font-medium hover:text-primary"
                            onClick={() => setOpenLesson(open ? null : lesson.id)}
                            aria-expanded={open}
                          >
                            {lesson.title}
                          </button>
                          {lesson.summary && (
                            <p className="mt-0.5 text-2xs text-muted-foreground">
                              {lesson.summary}
                            </p>
                          )}
                          {open && (
                            <div className="mt-3 space-y-3 border-l-2 border-border pl-3">
                              {lesson.content && (
                                <p className="whitespace-pre-wrap text-xs leading-relaxed">
                                  {lesson.content}
                                </p>
                              )}
                              {lesson.exercise && (
                                <div className="rounded-md bg-muted/50 p-3">
                                  <p className="text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
                                    Try it
                                  </p>
                                  <p className="mt-1 text-xs">{lesson.exercise}</p>
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                        {lesson.estimated_minutes && (
                          <span className="shrink-0 text-2xs text-muted-foreground">
                            {lesson.estimated_minutes} min
                          </span>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            </CardContent>
          </Card>
        ))}
      </div>
    </>
  );
}
