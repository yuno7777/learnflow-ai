import { ChevronRight } from "lucide-react";
import Link from "next/link";

import { Card } from "@/components/ui";
import { percent } from "@/lib/format";
import type { Assessment, Enrollment, Lesson } from "@/lib/types";

export type PathAssessment = Assessment & {
  latest_attempt: {
    status: "passed" | "retry" | "pending" | "unavailable";
    percent: number | null;
    topic: string | null;
  } | null;
};

export function assessmentLabel(quiz: PathAssessment) {
  const attempt = quiz.latest_attempt;
  if (!attempt) return quiz.difficulty;
  if (attempt.status === "pending") return "Awaiting review";
  if (attempt.status === "unavailable") return "Grade unavailable";
  return `${attempt.status === "passed" ? "Passed" : "Try again"} · ${attempt.percent}%`;
}

export function LearningPath({
  pending, quizzes, upcoming,
}: {
  pending: Enrollment[];
  quizzes: PathAssessment[];
  upcoming: Lesson[];
}) {
  const steps = [
    ...upcoming.map((lesson) => ({
      title: lesson.title,
      reason: lesson.estimated_minutes
        ? `Next in this course · ${lesson.estimated_minutes} min`
        : "Next in this course",
      href: `/learn/courses/${pending[0].course_id}?lesson=${encodeURIComponent(lesson.id)}`,
      priority: 1,
    })),
    ...quizzes.flatMap((quiz) => {
      const attempt = quiz.latest_attempt;
      if (attempt && attempt.status !== "retry") return [];
      const course = pending.find((item) => item.course_id === quiz.course_id);
      const reason = attempt
        ? `You scored ${attempt.percent}%. The pass mark is ${quiz.passing_score}%. ${attempt.topic ? `Review ${attempt.topic} before retrying.` : "Review your feedback before retrying."}`
        : course ? `Take this after finishing ${course.course_title ?? "your course"}.` : "Ready for your first attempt.";
      return [{
        title: quiz.title, reason, href: `/learn/assessments/${quiz.id}`,
        priority: attempt ? 0 : course ? 4 : 2,
      }];
    }),
    // The featured lesson already links to the first unfinished course.
    ...pending.slice(1).map((course) => ({
      title: course.course_title ?? "Course",
      reason: course.progress > 0
        ? `${percent(course.progress, 0)} complete. Continue where you left off.`
        : "Start your first lesson.",
      href: `/learn/courses/${course.course_id}`,
      priority: course.progress > 0 ? 1 : 3,
    })),
  ].sort((a, b) => a.priority - b.priority).slice(0, 3);

  if (!steps.length) return null;
  return (
    <section aria-labelledby="path-heading" className="mt-6">
      <h2 id="path-heading" className="mb-3 font-semibold">Your learning path</h2>
      <Card>
        <ol className="divide-y divide-border">
          {steps.map((step, index) => (
            <li key={step.href}>
              <Link href={step.href} className="flex items-center gap-3 p-4 hover:bg-muted/50">
                <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-full bg-primary/10 text-xs font-semibold text-primary">{index + 1}</span>
                <span className="min-w-0 flex-1 break-words">
                  <span className="block text-sm font-medium">{step.title}</span>
                  <span className="mt-1 block text-xs text-muted-foreground">{step.reason}</span>
                </span>
                <ChevronRight aria-hidden size={16} className="shrink-0 text-muted-foreground" />
              </Link>
            </li>
          ))}
        </ol>
      </Card>
    </section>
  );
}
