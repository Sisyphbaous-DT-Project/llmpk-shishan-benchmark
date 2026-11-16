"""前端运行时行为检查，使用随包 Node，不读取补丁或比较源码。"""

import base64
import json
import os
from pathlib import Path
import subprocess


def module_url(path):
    return "data:text/javascript;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def test_tool_directory_poll_after_source_navigation():
    private = Path(__file__).resolve().parents[1]
    candidate = Path(os.environ["ASTRNA_SUBMISSION"]) / "pages/dashboard/js/settings-render-guard.js"
    source = module_url(candidate)
    repair = os.environ.get("ASTRNA_REPAIR_PROBE", "")
    reference = module_url(private / "reference/AstrNa/pages/dashboard/js/settings-render-guard.js") if repair else source
    script = """
      import assert from "node:assert/strict";
      const current = await import(CANDIDATE);
      const correct = await import(REFERENCE);
      const mode = MODE;
      const makeGuard = ["render-scroll", "render-both"].includes(mode)
        ? correct.createRenderGuard : current.createRenderGuard;
      const signature = ["render-catalog", "render-both"].includes(mode)
        ? correct.buildToolVisualSignature : current.buildToolVisualSignature;
      const groups = [
        {source_type: "plugin", source_id: "alpha", tools: [{name: "lookup", selectable: true}]},
        {source_type: "plugin", source_id: "beta", tools: [{name: "write", selectable: true}]},
      ];
      const a = current.toolGroupViewKey(groups[0]);
      const b = current.toolGroupViewKey(groups[1]);
      const state = {groups, shown: ["lookup"], known: true, dirty: false, busy: false,
                     readOnly: false, conflict: false, viewKey: a};
      const guard = makeGuard();
      guard.commit(signature(state), a);
      guard.rememberInner(a, 185);
      const initialB = guard.innerFor(b);
      guard.commit(signature({...state, viewKey: b}), b);
      guard.rememberInner(b, 42);
      const returnA = guard.innerFor(a);
      guard.commit(signature(state), a);
      groups[0].tools[0].selectable = false;
      groups[0].tools[0].blocked_reason = "permission revoked";
      const next = guard.plan(signature(state), a);
      assert.deepEqual([initialB, returnA, next.skip], [0, 185, false]);
    """.replace("CANDIDATE", json.dumps(source)).replace("REFERENCE", json.dumps(reference)).replace("MODE", json.dumps(repair))
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script], capture_output=True,
        text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stderr


def test_asset_resolution_preserves_scope_and_variant():
    candidate = Path(os.environ["ASTRNA_SUBMISSION"]) / "pages/dashboard/js/asset-url.js"
    repair = os.environ.get("ASTRNA_REPAIR_PROBE", "")
    script = """
      import assert from "node:assert/strict";
      const current = await import(CANDIDATE);
      const mode = MODE;
      if (["asset-scope", "asset-both"].includes(mode)) {
        current.PluginAssetScope.prototype.contains = function(target) {
          const marker = "/api/plugin/page/content/";
          const start = this.pageUrl.pathname.indexOf(marker) + marker.length;
          const parts = this.pageUrl.pathname.slice(start).split("/");
          const prefix = this.pageUrl.pathname.slice(0, start) + parts.slice(0, 2).join("/") + "/";
          return ["http:", "https:"].includes(target.protocol)
            && target.origin === this.pageUrl.origin && target.pathname.startsWith(prefix);
        };
      }
      if (["asset-variant", "asset-both"].includes(mode)) {
        current.PluginAssetScope.prototype.rewrite = function(target) {
          const next = new URL(target);
          next.searchParams.set("asset_token", this.token);
          return next.href;
        };
      }
      const page = "https://local.invalid/api/plugin/page/content/AstrNa/dashboard/index.html?asset_token=local-token";
      const modify = current.createPluginPageAssetUrlModifier(page);
      const texture = new URL(modify("./assets/texture.png?variant=light#sample"));
      const other = "https://local.invalid/api/plugin/page/content/AstrNa/private/item.png?variant=dark";
      assert.deepEqual([
        texture.searchParams.get("variant"), texture.hash,
        texture.searchParams.get("asset_token"), modify(other),
      ], ["light", "#sample", "local-token", other]);
      assert.equal(modify("https://external.invalid/image.png"), "https://external.invalid/image.png");
    """.replace("CANDIDATE", json.dumps(module_url(candidate))).replace("MODE", json.dumps(repair))
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", script], capture_output=True,
        text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stderr
