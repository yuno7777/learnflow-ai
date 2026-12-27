import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";

import MyLearningPage from "@/app/learn/page";

function portal(withLessons = false) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["me"], { learner_id: "ada" });
  client.setQueryData(["learner", "ada"], { full_name: "Ada", enrollments: [
    { id: "1", course_id: "first", course_title: "First aid", progress: 0.75 },
    { id: "2", course_id: "food", course_title: "Food handling", progress: 0.5 },
    { id: "3", course_id: "writing", course_title: "Writing", progress: 0 },
  ] });
  client.setQueryData(["course", "first"], { modules: withLessons ? [{ lessons: [
    { id: "a", title: "Bandages" }, { id: "b", title: "Splints" },
  ] }] : [] });
  client.setQueryData(["assessments", "mine", "ada", "path"], { total: 4, items: [
    { id: "pass", title: "Basics", latest_attempt: { status: "passed", percent: 90 } },
    { id: "pending", title: "Review", latest_attempt: { status: "pending" } },
    { id: "new", title: "Equipment", latest_attempt: null },
    { id: "fire", title: "Fire safety", latest_attempt: { status: "retry", percent: 0, topic: "Escape routes" } },
  ].map(a => ({ passing_score: 70, ...a })) });
  render(<QueryClientProvider client={client}><MyLearningPage /></QueryClientProvider>);
}

it("continues the current course after the featured lesson", () => {
  portal(true);
  const path = within(screen.getByRole("region", { name: "Your learning path" }));
  expect(path.getByRole("link", { name: /Splints/ })).toHaveAttribute("href", "/learn/courses/first?lesson=b");
  expect(path.queryByText("Bandages")).toBeNull();
});

it("orders focused revision, ongoing courses and new work without repeating the featured course", () => {
  portal();
  const path = within(screen.getByRole("region", { name: "Your learning path" }));
  const steps = path.getAllByRole("listitem");
  expect(steps[0]).toHaveTextContent("Escape routes");
  expect(steps[0]).toHaveTextContent("0%");
  expect(within(steps[0]).getByRole("link")).toHaveAttribute("href", "/learn/assessments/fire");
  expect(steps[1]).toHaveTextContent("Food handling");
  expect(steps[2]).toHaveTextContent("Equipment");
  expect(path.queryByText("First aid")).toBeNull();
  expect(path.queryByText("Review")).toBeNull();
  expect(path.queryByText("Basics")).toBeNull();
  expect(screen.getByText("Awaiting review")).toBeVisible();
  expect(screen.getByText("Passed · 90%")).toBeVisible();
});
