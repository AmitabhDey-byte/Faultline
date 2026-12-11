#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");
const { join } = require("node:path");

const executable = join(__dirname, "..", "dist", "windows", "faultline.exe");
const child = spawn(executable, process.argv.slice(2), { stdio: "inherit" });

process.on("SIGINT", () => {});
child.once("error", (error) => {
    console.error("Faultline could not start its Windows executable.", error.code || "");
    process.exitCode = 1;
});
child.once("exit", (code, signal) => {
    process.exitCode = code ?? (signal === "SIGINT" ? 130 : 1);
});
