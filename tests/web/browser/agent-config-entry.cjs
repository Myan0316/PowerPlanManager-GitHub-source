// Shipped renderer + real Chromium with a mocked read-only bridge, no client.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

function mockDesktop(withBridge) {
  const id = "00000000-0000-4000-8000-000000000001";
  const state = window.agentCheck = {calls: [], pickers: [], configFiles: [], operations: [], visibilityListeners: new Map()};
  for (const target of [document, window]) {
    const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
    target.addEventListener = (type, callback, options) => {
      if (callback.name === "resetAgentCheckIfHidden") state.visibilityListeners.set(type, callback);
      return add(type, callback, options);
    };
    target.removeEventListener = (type, callback, options) => {
      if (state.visibilityListeners.get(type) === callback) state.visibilityListeners.delete(type);
      return remove(type, callback, options);
    };
  }
  Object.defineProperty(navigator, "clipboard", {get() { throw Error("must not read clipboard"); }});
  const api = {
    operation: async (...args) => {
      state.operations.push(args);
      if (args[0] !== "appearance") throw Error("must not change system");
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "normal"}};
    },
    preview_pasted_draft: async () => { throw Error("must not preview a power draft"); },
    plan_overview: async () => ({status: "ready", plans: [{id, name: "测试计划", active: true, timeouts: {display: {ac: 30, dc: 30}, sleep: {ac: 60, dc: 60}}}]}),
  };
  if (withBridge) {
    api.check_agent_setup_config_locally = (...args) => new Promise((resolve, reject) => state.calls.push({args, resolve, reject}));
    api.check_agent_setup_codex_file_locally = (...args) => new Promise(resolve => state.configFiles.push({args, resolve}));
    api.select_agent_setup_workspace_locally = (...args) => new Promise(resolve => state.pickers.push({args, resolve}));
  }
  window.pywebview = {api};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY ? {executablePath: process.env.PPM_CHROMIUM_BINARY} : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  const file = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;
  try {
    for (const withBridge of [true, false]) {
      const page = await browser.newPage({viewport: {width: 430, height: 620}, reducedMotion: "reduce"});
      page.setDefaultTimeout(5000);
      const errors = [], network = [];
      page.on("pageerror", error => errors.push(error.message));
      page.on("request", request => { if (/^https?:/.test(request.url())) network.push(request.url()); });
      await page.addInitScript(mockDesktop, withBridge);
      await page.goto(file);
      const button = page.getByRole("button", {name: "辅助定制", exact: true});
      const panel = page.locator("#panel");
      const summary = panel.locator("summary").filter({hasText: "连接已有助手（可选）"});
      const innerSummary = panel.locator("summary").filter({hasText: "离线核对已有配置"});
      const check = panel.getByRole("button", {name: "离线核对配置"});
      const pick = panel.getByRole("button", {name: "从已有源码目录填写路径"});
      const pickConfig = panel.getByRole("button", {name: "选择 Codex config.toml 并只读核对"});
      const config = panel.getByRole("textbox", {name: "配置预览（只添加一项，不替换其他配置）"});
      const python = panel.getByRole("textbox", {name: "独立 Python 环境的 python.exe"});
      const script = panel.getByRole("textbox", {name: "源码中的 query_mcp.py 路径"});
      const input = panel.getByRole("textbox", {name: /粘贴已有配置/});
      const visibilityCount = () => page.evaluate(() => agentCheck.visibilityListeners.size);
      const options = panel.getByRole("combobox", {name: "已有客户端"});
      const state = () => page.evaluate(() => agentCheck.calls.length);
      const status = panel.getByRole("status").filter({hasText: /连通|配置超过/});
      const privateText = "PRIVATE-CONFIG-TOKEN";
      const command = "C:\\本机\\.venv\\Scripts\\python.exe";
      const entry = "C:\\本机\\源码\\query_mcp.py";
      await button.click();
      await summary.click();
      await python.fill(command);
      await script.fill(entry);
      if (!withBridge) {
        await panel.getByText("当前版本无法离线核对粘贴的配置。仍可使用上面的配置预览。").waitFor();
        assert.equal(await check.count(), 0);
        assert.equal(await input.count(), 0);
        assert.equal(await pick.count(), 0);
      } else {
        const pickerCalls = () => page.evaluate(() => agentCheck.pickers.length);
        const waitPicker = panel.getByText("请在本机选择已有源码目录。", {exact: true});
        const chosenCommand = String.raw`D:\我的项目\.venv\Scripts\python.exe`;
        const chosenScript = String.raw`D:\我的项目\src\query_mcp.py`;
        const beginPick = async () => {
          const i = await pickerCalls();
          await pick.click();
          await waitPicker.waitFor();
          assert.deepEqual(await page.evaluate(index => agentCheck.pickers[index].args, i), []);
          return i;
        };
        const answerPick = (i, status = "paths_found") => page.evaluate(([index, stage, python, script]) =>
          agentCheck.pickers[index].resolve({status: stage, connection: "not_checked", command: python, script}),
        [i, status, chosenCommand, chosenScript]);
        assert.equal(await pickerCalls(), 0);
        let selecting = await beginPick();
        await answerPick(selecting, "cancelled");
        await panel.getByText("已取消选择，原路径保留。", {exact: true}).waitFor();
        assert.equal(await python.inputValue(), command);
        assert.equal(await script.inputValue(), entry);

        selecting = await beginPick();
        await python.fill(String.raw`C:\HandEntered\python.exe`);
        await answerPick(selecting);
        assert.equal(await python.inputValue(), String.raw`C:\HandEntered\python.exe`);
        assert.equal(await script.inputValue(), entry);

        selecting = await beginPick();
        await options.selectOption("stdio");
        await answerPick(selecting);
        assert.equal(await python.inputValue(), String.raw`C:\HandEntered\python.exe`);
        await options.selectOption("codex");

        selecting = await beginPick();
        await page.evaluate(async () => {
          await window.desktopEvent({type: "visibility", visible: false});
          await window.desktopEvent({type: "visibility", visible: true});
        });
        await answerPick(selecting);
        assert.equal(await waitPicker.count(), 0);
        assert.equal(await python.inputValue(), String.raw`C:\HandEntered\python.exe`);

        selecting = await beginPick();
        await summary.evaluate(node => { node.parentElement.open = false; node.parentElement.open = true; });
        await answerPick(selecting);
        assert.equal(await python.inputValue(), String.raw`C:\HandEntered\python.exe`);
        assert.equal(await waitPicker.count(), 0);

        selecting = await beginPick();
        await answerPick(selecting, "layout_not_found");
        await panel.getByText("没有找到约定的源码和 .venv 布局。可重新选目录或保留手填路径。", {exact: true}).waitFor();
        assert.equal(await script.inputValue(), entry);

        selecting = await beginPick();
        await answerPick(selecting, "cleanup_unconfirmed");
        await panel.getByText("无法确认检查用的目录或文件已关闭。原路径保留；如需重新选择，请先关闭并重开软件。", {exact: true}).waitFor();
        assert.equal(await script.inputValue(), entry);
        assert.equal(await python.inputValue(), String.raw`C:\HandEntered\python.exe`);
        assert.equal(await pickerCalls(), selecting + 1, "do not try another selection after an uncertain close");

        selecting = await beginPick();
        await answerPick(selecting);
        await panel.getByText("已填写路径，请核对下方配置。", {exact: true}).waitFor();
        await panel.getByText("只核对了文件位置，未验证文件内容、依赖或客户端连通。", {exact: true}).waitFor();
        assert.equal(await python.inputValue(), chosenCommand);
        assert.equal(await script.inputValue(), chosenScript);
        assert.equal(await config.inputValue(), "[mcp_servers.powerplanmanager]\ncommand = " +
          JSON.stringify(chosenCommand) + "\nargs = [" + JSON.stringify(chosenScript) + "]");
        assert.equal(await pickerCalls(), selecting + 1);
        await python.fill(command);
        await script.fill(entry);
        await innerSummary.click();
        assert.equal(await visibilityCount(), 2);
        assert.equal(await check.isEnabled(), false);
        await input.fill("测".repeat(45000));
        await status.waitFor();
        assert.equal(await check.isEnabled(), false);
        assert.equal(await state(), 0);

        await input.fill(privateText);
        assert.equal(await state(), 0, "typing must not submit");
        await check.focus();
        await page.keyboard.press("Enter");
        assert.equal(await input.inputValue(), "", "explicit dispatch clears text");
        assert.equal(await check.isEnabled(), false, "waiting cannot repeat dispatch");
        assert.equal(await state(), 1);
        assert.deepEqual(await page.evaluate(() => agentCheck.calls[0].args),
          ["codex", command, entry, privateText]);
        await page.evaluate(() => agentCheck.calls[0].resolve({
          status: "entry_matches", connection: "not_checked", message: "PRIVATE-RESULT"
        }));
        await panel.getByText("粘贴的配置项与预览一致。 未验证客户端连通。", {exact: true}).waitFor();
        assert.doesNotMatch(await panel.innerText(), /PRIVATE/);

        await input.fill(privateText);
        await check.click();
        await options.selectOption("stdio");
        assert.equal(await input.inputValue(), "", "changing format clears paste");
        await page.evaluate(() => agentCheck.calls[1].resolve({status: "conflicting_entry", connection: "not_checked"}));
        assert.equal(await status.count(), 0, "older result must not populate after changing format");

        await input.fill(privateText);
        await check.click();
        await innerSummary.click();
        await innerSummary.click();
        await page.evaluate(() => agentCheck.calls[2].resolve({status: "entry_matches", connection: "not_checked"}));
        assert.equal(await status.count(), 0, "older result must not populate after collapsing section");

        await input.fill(privateText);
        await check.click();
        await page.evaluate(() => agentCheck.calls[3].reject(Error("PRIVATE-ERROR")));
        await panel.getByText("暂时无法核对。可重新粘贴后重试。 未验证客户端连通。", {exact: true}).waitFor();
        assert.doesNotMatch(await panel.innerText(), /PRIVATE/);

        await input.fill(privateText);
        await check.click();
        await page.keyboard.press("Escape");
        await panel.waitFor({state: "hidden"});
        assert.equal(await visibilityCount(), 0, "closed panel must remove listeners");
        await page.evaluate(() => agentCheck.calls[4].resolve({status: "entry_matches", connection: "not_checked"}));
        await button.click();
        await summary.click();
        await innerSummary.click();
        assert.equal(await input.inputValue(), "");
        assert.equal(await status.count(), 0, "older result must not populate after closing panel");
        await python.fill(command);
        await script.fill(entry);
        await input.fill(privateText);
        await check.click();
        await python.fill("C:\\Other\\python.exe");
        await page.evaluate(() => agentCheck.calls[5].resolve({status: "entry_matches", connection: "not_checked"}));
        assert.equal(await status.count(), 0, "older result must not populate after editing paths");
        await input.fill(privateText);
        await page.keyboard.press("Escape");
        await panel.waitFor({state: "hidden"});
        assert.equal(await state(), 6, "unsubmitted paste must never be sent on close");
        assert.equal(await visibilityCount(), 0);
        await button.click();
        await summary.click();
        await innerSummary.click();
        assert.equal(await input.inputValue(), "");
        assert.equal(await visibilityCount(), 2, "reopen installs only its own listeners");
        await python.fill(command);
        await script.fill(entry);

        assert.equal(await page.evaluate(() => agentCheck.configFiles.length), 0);
        await pickConfig.click();
        await panel.getByText("请在本机选择 config.toml。", {exact: true}).waitFor();
        assert.deepEqual(await page.evaluate(() => agentCheck.configFiles[0].args), [command, entry]);
        assert.equal(await pickConfig.isEnabled(), false);
        await page.evaluate(() => agentCheck.configFiles[0].resolve({
          status: "missing_entry", connection: "not_checked", path: "PRIVATE-CONFIG-PATH", text: "PRIVATE-CONFIG-TEXT",
        }));
        await panel.getByText(/所选文件中没有 PowerPlanManager 条目.*未修改文件，也未验证客户端连通/).waitFor();
        assert.doesNotMatch(await panel.innerText(), /PRIVATE-CONFIG/);
        await pickConfig.click();
        await options.selectOption("stdio");
        await page.evaluate(() => agentCheck.configFiles[1].resolve({status: "entry_matches", connection: "not_checked"}));
        assert.equal(await pickConfig.isVisible(), false);
        assert.equal(await status.count(), 0, "Codex receipt cannot survive client change");
        await options.selectOption("codex");

        const pending = panel.getByText("正在本机核对…", {exact: true});
        const receipt = index => page.evaluate(i =>
          agentCheck.calls[i].resolve({status: "entry_matches", connection: "not_checked"}), index);
        const submit = async () => {
          const i = await state();
          await input.fill(privateText);
          await check.click();
          await pending.waitFor();
          return i;
        };
        const desktopVisible = visible => page.evaluate(value =>
          window.desktopEvent({type: "visibility", visible: value}), visible);
        const documentVisible = visible => page.evaluate(value => {
          Object.defineProperty(document, "hidden", {configurable: true, get: () => !value});
          document.dispatchEvent(new Event("visibilitychange"));
        }, visible);
        for (const setVisible of [desktopVisible, documentVisible]) {
          let i = await submit();
          await setVisible(false);
          await receipt(i);
          await setVisible(true);
          assert.equal(await pending.count(), 0, "hidden receipt cannot leave a loading status");
          assert.equal(await status.count(), 0);
          assert.equal(await state(), i + 1, "show must not submit again");

          i = await submit();
          await setVisible(false);
          await setVisible(true);
          await receipt(i);
          assert.equal(await pending.count(), 0);
          assert.equal(await status.count(), 0, "receipt after showing still belongs to hidden generation");
          assert.equal(await state(), i + 1);

          await input.fill(privateText);
          await setVisible(false);
          await setVisible(true);
          assert.equal(await input.inputValue(), "", "hide must clear unsent sensitive text");
          assert.equal(await check.isEnabled(), false);
          assert.equal(await state(), i + 1, "hide/show must not submit unsent paste");
        }
      }
      assert.deepEqual(errors, []);
      assert.deepEqual(network, []);
      assert.ok((await page.evaluate(() => agentCheck.operations)).every(([command]) => command === "appearance"));
      await page.close();
    }
    console.log("Agent config entry: bounded native path selection, manual edit protection, offline paste/file checks, stale results and redaction passed.");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
