import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { LearningSnapshot, rangeStart, dailyCsv } from "@/app/dashboard/learning-snapshot";

const stats = {
  enrollment_count: 8, completed_count: 2, in_progress_count: 5, not_started_count: 1,
  inactive_count: 2, total_learners: 6, active_learners: 4, average_assessment_score: 0,
};

it("distinguishes enrollment stages from distinct people and preserves zero scores", () => {
  render(<LearningSnapshot data={stats} />);
  expect(screen.getByText("25%")).toBeVisible();
  expect(screen.getByText("2 of 8 enrollments complete")).toBeVisible();
  expect(screen.getByText("0%")).toBeVisible();
  expect(screen.getByText(/2 learners have unfinished/)).toBeVisible();
});

it("does not report a completion rate when the segment is empty", () => {
  render(<LearningSnapshot data={{ ...stats, enrollment_count: 0, completed_count: 0,
    in_progress_count: 0, not_started_count: 0, inactive_count: 0, average_assessment_score: null }} />);
  expect(screen.getByText("No enrollments in this selection")).toBeVisible();
  expect(screen.queryByText("0%")).toBeNull();
});

it("uses inclusive UTC dates and exports actual daily values without rounding", () => {
  expect(rangeStart(7, new Date("2026-01-02T23:10:00Z"))).toBe("2025-12-27T00:00:00.000Z");
  expect(dailyCsv("cost", [{date:"2026-01-02",value:0.000054,secondary:null}]))
    .toBe("date,cost\r\n2026-01-02,0.000054\r\n");
});
