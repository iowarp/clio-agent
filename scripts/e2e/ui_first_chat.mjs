// The UI first-chat smoke: run by e2e/test_ui_first_chat.py through ui_check.mjs after
// it sent "What is the meeting code in notes.txt?" and the turn went idle.
// E2E_TOKEN is the code the file holds; the answer must show it, with the read row above it.
// The scripted answer quotes the tool result, so the token sits inside the answer text.
export default async function (page, shot, { expect }) {
  const token = process.env.E2E_TOKEN;
  if (!token) throw new Error("E2E_TOKEN is not set");
  const answer = page.getByText("Your notes say:").locator("visible=true").first();
  await expect(answer).toBeVisible({ timeout: 60000 });
  await expect(answer).toContainText(token);
  await expect(page.locator('[data-slot="activity-row"]').first()).toBeVisible();
  const composer = page.locator('[data-slot="clio-composer"]').first();
  await expect(composer.getByRole("button", { name: "Stop" })).toHaveCount(0);
  await expect(composer.locator('[contenteditable="true"]').first()).toBeEditable();
  await shot("answer");
}
