// Real Chromium and mocked desktop bridge. Never opens OS Settings or writes the registry.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;
function fixture() {
  const state = window.loginAudit = {opened:[], reads:0, preferences:0, changes:[], pending:[], holdRead:false,
    pendingPreferences:[], holdPreferences:false, status:"requested",
    login:{state:"off", token:"original", message:"仅对当前 Windows 用户生效。"}};
  window.pywebview = {api:{
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value:{Mode:"Light", Accent:"Ocean", Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    preferences: async () => {
      state.preferences++;
      const payload = {settings:{StartInTray:false, CloseAction:"exit"}, login:{...state.login},
        tray:false, issue:"", version:"test"};
      if (state.holdPreferences) return new Promise(resolve => state.pendingPreferences.push(() => resolve(payload)));
      return payload;
    },
    authorization_status: async () => {
      if (state.tokenStatus === "throw") throw Error("private token details");
      return {available:false, policy:"onSave", expires:null, elevated:state.tokenStatus};
    },
    read_login_registration_locally: async () => {
      state.reads++;
      if (state.holdRead) return new Promise(resolve => state.pending.push(resolve));
      return {...state.login};
    },
    open_windows_startup_apps_locally: async (...args) => {
      state.opened.push(args);
      if (state.status === "throw") throw Error("private process details");
      return {status:state.status};
    },
    change_login: async (action, review) => {
      state.changes.push([action, review]);
      state.login = {state:"off", token:"new-off", message:"仅对当前 Windows 用户生效。"};
      return {...state.login};
    },
  }};
}

async function staleInitialPreferences(browser, delayed) {
  const page = await browser.newPage({viewport:{width:364,height:490}});
  page.setDefaultTimeout(12000);
  try {
    await page.addInitScript(fixture);
    await page.goto(url, {waitUntil:"domcontentloaded", timeout:25000});
    await page.evaluate(value => { loginAudit.holdPreferences = value; }, delayed);
    await page.locator("#settings-button").click();
    if (delayed) await page.waitForFunction(() => loginAudit.pendingPreferences.length === 1);
    else await page.locator("#settings #settings-nav").getByRole("button", {name:/^常规/}).waitFor();
    await page.evaluate(() => {
      window.desktopVisible = false;
      window.dispatchEvent(new Event("ppm-desktop-visibility"));
      loginAudit.login = {state:"on", token:"current-on", message:"现已登记当前副本。"};
      window.desktopVisible = true;
      window.dispatchEvent(new Event("ppm-desktop-visibility"));
      loginAudit.holdPreferences = false;
      loginAudit.pendingPreferences.shift()?.();
    });
    const dialog = page.locator("#settings");
    await dialog.getByRole("button", {name:/^常规/}).click();
    const state = dialog.locator("#login-registration-evidence");
    const startup = dialog.getByRole("switch", {name:"登记为 Windows 登录启动"});
    await state.getByText("登记状态：无法核实。", {exact:true}).waitFor();
    assert.equal(await startup.isDisabled(), true);
    assert.equal(await startup.isChecked(), false);
    assert.equal(await dialog.getByRole("combobox", {name:"关闭窗口时"}).inputValue(), "exit");
    assert.deepEqual(await page.evaluate(() => loginAudit.changes), []);
    await dialog.getByRole("button", {name:"刷新登录登记"}).click();
    await state.getByText("登记状态：已登记当前副本。", {exact:true}).waitFor();
    assert.equal(await startup.isDisabled(), false);
    assert.equal(await startup.isChecked(), true);
    await startup.click();
    await state.getByText("登记状态：未登记本程序。", {exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(() => loginAudit.changes), [["disable","current-on"]]);
  } finally {
    await page.close();
  }
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:490}});
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture);
    await page.goto(url, {waitUntil:"domcontentloaded", timeout:25000});
    const dialog = page.locator("#settings");
    const entry = page.locator("#settings-button");
    const initial = dialog.getByRole("button", {name:/^常规/});
    const state = dialog.locator("#login-registration-evidence");
    const startup = dialog.getByRole("switch", {name:"登记为 Windows 登录启动"});
    const refresh = dialog.getByRole("button", {name:"刷新登录登记"});
    const openWindows = dialog.getByRole("button", {name:"在 Windows 中核对"});
    const note = dialog.locator("#settings-note");
    async function openGeneral() {
      await entry.click();
      await dialog.waitFor();
      await initial.click();
      await state.waitFor();
    }
    const readAudit = () => page.evaluate(() => ({opened:loginAudit.opened, reads:loginAudit.reads,
                                                  preferences:loginAudit.preferences, changes:loginAudit.changes}));

    await openGeneral();
    await state.getByText("登记状态：未登记本程序。", {exact:true}).waitFor();
    assert.equal(await startup.isChecked(), false);
    await dialog.getByText(/登记不等于 Windows 已允许启动/).waitFor();
    assert.deepEqual(await readAudit(), {opened:[], reads:0, preferences:1, changes:[]});
    await page.evaluate(() => {
      loginAudit.login = {state:"on", token:"verified-new", message:"已注册当前路径。Windows 启动应用设置仍可能限制运行。"};
    });
    await refresh.focus();
    await page.keyboard.press("Enter");
    await state.getByText("登记状态：已登记当前副本。", {exact:true}).waitFor();
    await note.getByText(/已重新核对登记/).waitFor();
    assert.equal(await startup.isChecked(), true);
    await page.waitForFunction(() => document.activeElement.textContent === "刷新登录登记");

    await openWindows.evaluate(button => {
      button.dispatchEvent(new MouseEvent("click", {bubbles:true, cancelable:true}));
      button.click();
    });
    assert.deepEqual((await readAudit()).opened, []);

    await openWindows.focus();
    await page.keyboard.press("Enter");
    await note.getByText(/已请求打开 Windows 设置.*未更改任何开关/).waitFor();
    assert.equal(await startup.isChecked(), true);
    assert.deepEqual(await readAudit(), {opened:[[]], reads:1, preferences:1, changes:[]});
    await page.evaluate(() => { loginAudit.status = "throw"; });
    await openWindows.click();
    await note.getByText(/未能确认已打开.*手动进入 Windows 设置/).waitFor();
    assert.doesNotMatch(await note.textContent(), /private/);
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);

    for (const boundary of ["document", "native", "focus"]) {
      await page.evaluate(() => { loginAudit.holdRead = true; });
      await refresh.click();
      await page.waitForFunction(() => loginAudit.pending.length === 1);
      await page.evaluate(source => {
        if (source === "document") {
          for (const value of [true,false]) {
            Object.defineProperty(document, "hidden", {configurable:true, value});
            document.dispatchEvent(new Event("visibilitychange"));
          }
          delete document.hidden;
        } else if (source === "native") {
          for (const visible of [false,true]) {
            window.desktopVisible = visible;
            window.dispatchEvent(new Event("ppm-desktop-visibility"));
          }
        } else {
          window.dispatchEvent(new Event("blur"));
          window.dispatchEvent(new Event("focus"));
        }
        loginAudit.holdRead = false;
        loginAudit.pending.shift()({state:"moved", token:"stale-review",
                                    oldPath:"D:\\Ignored\\app.exe", newPath:"C:\\Fixed\\app.exe"});
      }, boundary);
      await state.getByText("登记状态：无法核实。", {exact:true}).waitFor();
      await note.getByText(/窗口状态已变化/).waitFor();
      assert.equal(await startup.isDisabled(), true);
      assert.equal(await dialog.getByRole("button", {name:"修复登记路径"}).isHidden(), true);
      await refresh.click();
      await state.getByText("登记状态：已登记当前副本。", {exact:true}).waitFor();
      assert.equal(await startup.isDisabled(), false);
    }

    // Existing explicit registration changes use the refreshed snapshot.
    await startup.click();
    await state.getByText("登记状态：未登记本程序。", {exact:true}).waitFor();
    assert.deepEqual((await readAudit()).changes, [["disable","verified-new"]]);
    await page.evaluate(() => {
      loginAudit.login = {state:"on", token:"again", message:"已登记"};
    });
    await refresh.click();
    await state.getByText("登记状态：已登记当前副本。", {exact:true}).waitFor();
    await page.evaluate(() => {
      loginAudit.login = {state:"blocked", message:"系统拒绝读取当前用户的登录启动项。"};
    });
    await refresh.click();
    await state.getByText("登记状态：系统拒绝读取。", {exact:true}).waitFor();
    assert.equal(await startup.isChecked(), false);
    assert.equal(await startup.isDisabled(), true);
    await note.getByText(/仍未能核实登录登记/).waitFor();

    // Path guidance and registration refresh remain usable against an older bridge.
    await page.keyboard.press("Escape");
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.evaluate(() => {
      delete window.pywebview.api.read_login_registration_locally;
      delete window.pywebview.api.open_windows_startup_apps_locally;
      loginAudit.login = {state:"off", token:"legacy-off", message:"仅对当前 Windows 用户生效。"};
    });
    await openGeneral();
    assert.equal(await openWindows.isHidden(), true);
    await dialog.getByText(/Windows 设置 → 应用 → 启动/).waitFor();
    const beforeLegacy = await readAudit();
    await page.evaluate(() => {
      loginAudit.login = {state:"moved", token:"legacy-moved", oldPath:"D:\\Old\\app.exe",
                          newPath:"C:\\Current\\app.exe", message:"登记指向其他目录。"};
    });
    await refresh.click();
    await state.getByText("登记状态：已登记其他副本。", {exact:true}).waitFor();
    await dialog.getByRole("button", {name:"修复登记路径"}).waitFor();
    const afterLegacy = await readAudit();
    assert.equal(afterLegacy.preferences, beforeLegacy.preferences + 1);
    assert.equal(afterLegacy.reads, beforeLegacy.reads);
    assert.deepEqual(afterLegacy.changes, beforeLegacy.changes);
    assert.deepEqual(afterLegacy.opened, [[],[]]);
    for (const [tokenStatus, label] of [
      [false, "主程序未以管理员权限运行"],
      [true, "主程序已是管理员进程"],
      [null, "无法核对主程序的管理员权限"],
      ["throw", "无法核对主程序的管理员权限"]
    ]) {
      await page.evaluate(value => { loginAudit.tokenStatus = value; }, tokenStatus);
      await dialog.locator("#settings-back").click();
      await dialog.locator("#settings-nav [data-tab=permission]").click();
      await dialog.getByText(label, {exact:true}).waitFor();
      await dialog.getByText("保存时按需申请", {exact:true}).waitFor();
      const tips = dialog.getByText("如何手动以管理员身份运行", {exact:true});
      await tips.focus();
      await page.keyboard.press("Enter");
      await dialog.getByText(/在文件资源管理器中右键点击.*PowerPlanManager.exe/).waitFor();
      await dialog.getByRole("switch", {name:"允许本机工具只读查询"}).waitFor();
      assert.doesNotMatch(await dialog.innerText(), /private token details/);
    }
    assert.deepEqual(await readAudit(), afterLegacy, "privilege guidance does not change registration or open Windows Settings");
    assert.deepEqual(errors, []);
    await page.close();
    await staleInitialPreferences(browser, true);
    await staleInitialPreferences(browser, false);
    console.log("Login startup verification: registration vs effective switch, fixed open, zero unintended writes, and legacy refresh passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
