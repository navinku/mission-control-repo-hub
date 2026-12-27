// Self-test for the cost charts' numbers (no browser).  node selftest_costlogic.js
const fs = require("fs"), assert = require("assert");
const Cost = new Function(fs.readFileSync(__dirname + "/costlogic.js", "utf8") + "; return Cost;")();

const nums = rows => rows.map(r => r.map(c => { const s = String(c).replace(/[$,%+]/g, ""); return s !== "" && !isNaN(s) ? +s : null; }));
const mk = (headers, rows) => ({ name: "t", headers, rows: rows.map(r => r.map(String)), nums: nums(rows) });
const days = ["2026-12-19", "2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"];

// week 2: accounts by day, one rising, one falling, one flat
const wk2 = { title: "AWS Cost Report: Last 7 Days", received: 1798000000, tables: [mk(["Account", ...days], [
  ["prod-usea1", 100, 110, 130, 150, 170, 190, 210], ["dev", 80, 70, 60, 50, 40, 30, 20], ["cicd", 50, 51, 49, 50, 50, 51, 50]])] };
// the previous report has totals per account
const wk1 = { title: "AWS Cost Report: Last 7 Days", received: 1797400000, tables: [mk(["Account", "Cost"], [["prod-usea1", "$600"], ["dev", "$500"], ["cicd", "$350"]])] };

const m = Cost.movers(wk2.tables.map(Cost.analyse), wk1.tables.map(Cost.analyse));
const by = Object.fromEntries(m.list.map(x => [x.label, x]));
assert.equal(by["prod-usea1"].dir, "up"); assert.equal(by["dev"].dir, "down"); assert.equal(by["cicd"].dir, "flat");
assert.equal(by["prod-usea1"].src, "the previous report");
assert.ok(Math.abs(by["prod-usea1"].diff - (1060 - 600)) < 0.01, by["prod-usea1"].diff);
assert.equal(m.list[0].label, "prod-usea1");                       // biggest dollar change first

// no previous report: direction comes from the first half of the week against the second
const m2 = Cost.movers(wk2.tables.map(Cost.analyse), null);
assert.equal(Object.fromEntries(m2.list.map(x => [x.label, x]))["dev"].dir, "down");
assert.equal(m2.sources[0], "the start of the period");

// a report with its own change column
const rk = { title: "t", tables: [mk(["Service", "Cost", "Change vs previous 7 days"], [["EC2", "$5000", "+12.5%"], ["RDS", "$3200", "-4.0%"], ["Total", "$8200", ""]])] };
const m3 = Cost.movers(rk.tables.map(Cost.analyse), null);
assert.equal(m3.total, 8200); assert.equal(m3.list[0].dir, "up"); assert.equal(m3.list[0].src, "the report's own comparison");

const h = Cost.headline(wk2, wk1);
assert.equal(h.cur, ""); assert.ok(h.total > 1000 && h.pct != null && h.topUp.label === "prod-usea1");
assert.ok(Cost.renderReport(wk2, [wk1, wk2], wk1).includes("Going up"));
assert.ok(Cost.renderReport(wk2, [wk2], null).includes("second report email"));
assert.equal(Cost.headline({ tables: [] }, null), null);
// account IDs are shown with the name you gave them, and every account gets its own up / down row
Cost.setNames({ "111111111111": "prod-usea1" });
const ids = { title: "t", received: 1798000000, tables: [mk(["Account", "Cost"], [["111111111111", "$900"], ["222222222222", "$100"]])] };
const idsPrev = { title: "t", received: 1797400000, tables: [mk(["Account", "Cost"], [["111111111111", "$600"], ["222222222222", "$300"]])] };
const html = Cost.renderReport(ids, [idsPrev, ids], idsPrev);
assert.ok(html.includes("prod-usea1 (111111111111)") && html.includes("222222222222"));
assert.equal((html.match(/<tr data-dir="/g) || []).length, 2);
assert.ok(html.includes('data-dir="up"') && html.includes('data-dir="down"') && html.includes("Weekly trend"));
Cost.setNames({});
console.log("costlogic selftest ok");
