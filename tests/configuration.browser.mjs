// Run with the ERP modal browser test and an isolated Banking provider fixture.
export const heading = "Bank connections";

export async function exercise(frame) {
  await frame.getByRole("button", {name: "Find business banks"}).click();
  await frame.getByRole("button", {name: "Connect bank account"}).waitFor();
}
