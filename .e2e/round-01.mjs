const existing = (await listTaskSpaces()).find((s) => s.name === "软考学习台E2E");
const task = existing ? await useTaskSpace("软考学习台E2E") : await createTaskSpace("软考学习台E2E");
const page = task.page("p1");
await page.goto("http://127.0.0.1:8765/");
await page.waitForFunction(() => document.querySelector("#view") && !document.querySelector("#view .loading"), undefined, { timeout: 15000 });
const info = await page.evaluate(() => ({
  title: document.title,
  hash: location.hash,
  text: document.querySelector("#view").innerText.slice(0, 1400),
  modal: document.querySelector("#modalRoot").innerText.slice(0, 300),
}));
console.log(JSON.stringify(info, null, 2));
console.log(await page.snapshot({ scope: "full_page" }));
