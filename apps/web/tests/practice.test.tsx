import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api } from "@/lib/api";
import { Practice } from "@/app/learn/results/practice";

it("repeats missed questions after the remaining items and keeps the grade separate", async () => {
  vi.spyOn(api, "get").mockResolvedValue({
    review_misses: true,
    questions: ["First", "Second"].map(prompt => ({ id: prompt, prompt, options: ["yes", "no"] })),
  });
  const check = vi.spyOn(api, "post").mockResolvedValueOnce({ correct: false })
    .mockResolvedValue({ correct: true });
  render(<Practice id="attempt" topics={["Evacuation"]} />);
  const click = async (name: string) => {
    const button = await screen.findByRole("button", { name });
    await act(async () => { fireEvent.click(button); });
  };
  await click("Start practice");
  const answer = async (prompt: string) => {
    await screen.findByText(prompt);
    fireEvent.click(screen.getByLabelText("yes"));
    await click("Check answer");
  };
  await answer("First");
  expect(await screen.findByText(/Try this again/)).toBeVisible();
  expect(screen.getByText(/Evacuation/)).toBeVisible();
  await click("Next question");
  await answer("Second");
  await click("Next question");
  await answer("First");
  expect(await screen.findByText(/Practice complete/)).toBeVisible();
  expect(check).toHaveBeenCalledTimes(3);
  expect(check).toHaveBeenLastCalledWith("/api/v1/submissions/attempt/practice", {
    question_id: "First", answer: "yes",
  });
  vi.restoreAllMocks();
});
