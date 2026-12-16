//! `freefall-app`: Freefall in the notification area (Windows). No console
//! window; `freefall-windows` is the command-line client.

#![cfg_attr(windows, windows_subsystem = "windows")]

fn main() {
    std::process::exit(freefall_windows::app_main());
}
