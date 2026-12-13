// Arkstead Control: a small menu-bar (Mac) / tray (Windows, Linux) app that starts the Arkstead server,
// watches it, brings it back if it crashes, and opens the web pages. It never shows music or discs itself:
// the web pages are the whole app. See docs/PACKAGING.md, step 3.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, Wry};
use tauri_plugin_autostart::{MacosLauncher, ManagerExt};
use tauri_plugin_opener::OpenerExt;

// ---------------------------------------------------------------- settings (kept even when the server is off)
#[derive(Serialize, Deserialize, Clone)]
#[serde(default)]
struct Settings {
    port: u16,
    /// The server's launcher (`arkstead`, or `arkstead.cmd` on Windows). Empty: the one inside this app, then a git checkout.
    server: String,
    /// The archive folder to pass to the server. Empty: the server's own choice (set in the web pages).
    archive: String,
    /// Leave the server running when Control quits.
    keep_running: bool,
    /// Start the server when Control starts.
    start_server: bool,
    /// Open the pages in Control's own window instead of the browser.
    own_window: bool,
}
impl Default for Settings {
    fn default() -> Self {
        Settings { port: 8787, server: String::new(), archive: String::new(), keep_running: true, start_server: true, own_window: false }
    }
}

fn config_file(app: &AppHandle) -> PathBuf {
    if let Ok(p) = std::env::var("ARKSTEAD_CONTROL_CONFIG") { return PathBuf::from(p); } // a second setup, e.g. for testing
    app.path().app_config_dir().unwrap_or_else(|_| std::env::temp_dir()).join("control.json")
}
fn load_settings(app: &AppHandle) -> Settings {
    fs::read_to_string(config_file(app)).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or_default()
}
fn save_settings(app: &AppHandle, s: &Settings) {
    let p = config_file(app);
    if let Some(d) = p.parent() { let _ = fs::create_dir_all(d); }
    if let Ok(j) = serde_json::to_string_pretty(s) { let _ = fs::write(p, j); }
}
fn log_file(app: &AppHandle) -> PathBuf {
    if let Ok(p) = std::env::var("ARKSTEAD_CONTROL_CONFIG") { return PathBuf::from(p).with_file_name("server.log"); }
    let d = app.path().app_log_dir().unwrap_or_else(|_| std::env::temp_dir());
    let _ = fs::create_dir_all(&d);
    d.join("server.log")
}

// ---------------------------------------------------------------- the server
#[derive(Clone, PartialEq)]
enum Health { Up(serde_json::Value), Busy, Down }

/// GET /api/health on this computer. A server that accepts the connection but is slow to answer counts as busy, not down.
fn health(port: u16) -> Health {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut s) = TcpStream::connect_timeout(&addr, Duration::from_millis(800)) else { return Health::Down };
    let _ = s.set_read_timeout(Some(Duration::from_secs(6)));
    let _ = s.set_write_timeout(Some(Duration::from_secs(2)));
    if s.write_all(format!("GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nUser-Agent: arkstead-control\r\n\r\n").as_bytes()).is_err() {
        return Health::Busy;
    }
    let mut buf = Vec::new();
    if s.read_to_end(&mut buf).is_err() && buf.is_empty() { return Health::Busy; }
    let text = String::from_utf8_lossy(&buf);
    let body = text.split_once("\r\n\r\n").map(|x| x.1).unwrap_or("");
    serde_json::from_str(body).map(Health::Up).unwrap_or(Health::Busy)
}

/// Where the server's launcher is: the setting, ARKSTEAD_SERVER, inside this app, then the git checkout Control was built from.
fn find_server(app: &AppHandle, s: &Settings) -> Option<PathBuf> {
    let name = if cfg!(windows) { "arkstead.cmd" } else { "arkstead" };
    let mut c: Vec<PathBuf> = Vec::new();
    if !s.server.is_empty() { c.push(PathBuf::from(&s.server)); }
    if let Ok(v) = std::env::var("ARKSTEAD_SERVER") { c.push(PathBuf::from(v)); }
    if let Ok(r) = app.path().resource_dir() { c.push(r.join("server").join(name)); }
    c.push(Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("arkstead"));
    c.into_iter().find(|p| p.is_file())
}

fn spawn_server(app: &AppHandle, s: &Settings, launcher: &Path) -> std::io::Result<Child> {
    let lp = log_file(app);
    if fs::metadata(&lp).map(|m| m.len() > 5 << 20).unwrap_or(false) { let _ = fs::rename(&lp, lp.with_extension("old.log")); }
    let mut log = OpenOptions::new().create(true).append(true).open(&lp)?;
    let _ = writeln!(log, "\n--- Arkstead Control started the server ({}) ---", launcher.display());
    let mut args: Vec<String> = vec!["serve".into(), "--port".into(), s.port.to_string()];
    if !s.archive.is_empty() { args.push("--archive".into()); args.push(s.archive.clone()); }
    let mut cmd = if cfg!(windows) {
        let mut c = Command::new("cmd");
        c.arg("/C").arg(launcher).args(&args);
        c
    } else {
        let mut c = Command::new(launcher);
        c.args(&args);
        c
    };
    cmd.stdin(Stdio::null()).stdout(Stdio::from(log.try_clone()?)).stderr(Stdio::from(log));
    if let Some(d) = launcher.parent() { cmd.current_dir(d); }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        cmd.process_group(0); // its own group: quitting Control doesn't take the server with it unless asked
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000 | 0x0000_0200); // no console window, own process group
    }
    cmd.spawn()
}

fn stop_child(child: &mut Child) {
    #[cfg(unix)]
    {
        let _ = Command::new("kill").arg("-TERM").arg(child.id().to_string()).status();
        for _ in 0..50 {
            if let Ok(Some(_)) = child.try_wait() { return; }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    #[cfg(windows)]
    { let _ = Command::new("taskkill").args(["/T", "/F", "/PID", &child.id().to_string()]).status(); }
    let _ = child.kill();
    let _ = child.wait();
}

// ---------------------------------------------------------------- the watcher
struct Watch {
    settings: Settings,
    child: Option<Child>,
    want: bool,                 // the owner wants the server running
    crashes: Vec<Instant>,      // recent crashes, to wait longer between tries and to give up
    next_try: Option<Instant>,
    gave_up: bool,
    started_at: Option<Instant>,
    last: String,
    shown: String,
    outside_seen: Option<Instant>, // last time a server Control didn't start was answering
}
type Shared = Arc<Mutex<Watch>>;

struct Items {
    status: MenuItem<Wry>,
    detail: MenuItem<Wry>,
    start: MenuItem<Wry>,
    stop: MenuItem<Wry>,
    restart: MenuItem<Wry>,
    login: CheckMenuItem<Wry>,
    keep: CheckMenuItem<Wry>,
    window: CheckMenuItem<Wry>,
}

fn tick(app: &AppHandle, w: &Shared, items: &Items) {
    let port = w.lock().unwrap().settings.port;
    let h = health(port); // no lock held while waiting on the network
    let mut g = w.lock().unwrap();
    let now = Instant::now();
    // Did our server stop by itself?
    let mut ended = None;
    if let Some(c) = g.child.as_mut() {
        if let Ok(Some(st)) = c.try_wait() { ended = Some(st); }
    }
    if let Some(st) = ended {
        g.child = None;
        if g.want && h == Health::Down {
            g.crashes.retain(|t| now.duration_since(*t) < Duration::from_secs(600));
            g.crashes.push(now);
            let n = g.crashes.len() as u32;
            if n >= 5 {
                g.gave_up = true;
                g.want = false;
            } else {
                g.next_try = Some(now + Duration::from_secs(2u64.pow(n).min(60)));
            }
            let _ = OpenOptions::new().append(true).open(log_file(app)).map(|mut f| writeln!(f, "--- server stopped ({st}) ---"));
        }
    }
    if g.child.is_none() && h != Health::Down { g.outside_seen = Some(now); }
    // A server started some other way (a launch agent, a terminal) that just went away is usually coming straight
    // back: give it a minute before starting a second one that would fight it for the port.
    let outside_wait = g.outside_seen.map_or(false, |t| now.duration_since(t) < Duration::from_secs(60));
    // Start it when wanted, not running anywhere, and the wait after a crash is over.
    if g.want && g.child.is_none() && h == Health::Down && !outside_wait && g.next_try.map_or(true, |t| now >= t) {
        let s = g.settings.clone();
        match find_server(app, &s) {
            Some(l) => match spawn_server(app, &s, &l) {
                Ok(c) => { g.child = Some(c); g.started_at = Some(now); g.next_try = Some(now + Duration::from_secs(20)); }
                Err(e) => { g.last = format!("Couldn't start it: {e}"); g.next_try = Some(now + Duration::from_secs(30)); }
            },
            None => { g.last = "Server not found: set it in control.json".into(); g.next_try = Some(now + Duration::from_secs(30)); }
        }
    }
    let ours = g.child.is_some();
    let starting = ours && h == Health::Down && g.started_at.map_or(false, |t| now.duration_since(t) < Duration::from_secs(90));
    let (status, detail) = match &h {
        Health::Up(j) => {
            let st = if j.get("station").and_then(|v| v.as_bool()).unwrap_or(false) {
                format!("disc station {}", j.get("station_state").and_then(|v| v.as_str()).unwrap_or("on"))
            } else { "disc station off".into() };
            let free = j.get("free_pct").and_then(|v| v.as_f64()).map(|f| format!(" · {f:.0}% free")).unwrap_or_default();
            (format!("● Running{}", if ours { "" } else { " (started outside Control)" }), format!("127.0.0.1:{port} · {st}{free}"))
        }
        Health::Busy => ("● Running · busy".into(), format!("127.0.0.1:{port} · slow to answer")),
        Health::Down if starting => ("◌ Starting…".into(), format!("127.0.0.1:{port}")),
        Health::Down if outside_wait && g.want => ("◌ Waiting for the server to come back".into(), "it was started outside Control".into()),
        Health::Down if g.gave_up => ("✕ Crashed 5 times · stopped trying".into(), "Open the server log to see why".into()),
        Health::Down if g.want && !g.crashes.is_empty() => {
            let secs = g.next_try.map(|t| t.saturating_duration_since(now).as_secs()).unwrap_or(0);
            ("✕ Crashed · starting again".into(), if secs > 0 { format!("in {secs} s") } else { "now".into() })
        }
        Health::Down if g.want => ("◌ Not running".into(), if g.last.is_empty() { format!("127.0.0.1:{port}") } else { g.last.clone() }),
        Health::Down => ("○ Stopped".into(), format!("127.0.0.1:{port}")),
    };
    if matches!(h, Health::Up(_)) { g.crashes.clear(); g.gave_up = false; g.last.clear(); }
    let up = h != Health::Down;
    let line = format!("{status} | {detail}");
    if line != g.shown { eprintln!("[control] {line}"); g.shown = line; }
    drop(g);
    let _ = items.status.set_text(&status);
    let _ = items.detail.set_text(&detail);
    let _ = items.start.set_enabled(!up && !starting);
    let _ = items.stop.set_enabled(ours);
    let _ = items.restart.set_enabled(ours);
    if let Some(t) = app.tray_by_id("main") { let _ = t.set_tooltip(Some(format!("Arkstead · {status}"))); }
}

fn open_pages(app: &AppHandle, w: &Shared) {
    let s = w.lock().unwrap().settings.clone();
    let url = format!("http://127.0.0.1:{}/", s.port);
    if s.own_window {
        if let Some(win) = app.get_webview_window("arkstead") {
            let _ = win.show();
            let _ = win.set_focus();
            return;
        }
        if let Ok(u) = url.parse() {
            let _ = WebviewWindowBuilder::new(app, "arkstead", WebviewUrl::External(u)).title("Arkstead").inner_size(1280.0, 860.0).build();
        }
    } else {
        let _ = app.opener().open_url(url, None::<&str>);
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            // Opening Control again just opens Arkstead
            if let Some(w) = app.try_state::<Shared>() { open_pages(app, &w.inner().clone()); }
        }))
        .plugin(tauri_plugin_autostart::init(MacosLauncher::LaunchAgent, None))
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory); // menu bar only, no Dock icon
            let h = app.handle().clone();
            let settings = load_settings(&h);
            save_settings(&h, &settings); // writes the defaults the first time, so they can be found and changed
            let w: Shared = Arc::new(Mutex::new(Watch {
                want: settings.start_server, settings: settings.clone(), child: None, crashes: Vec::new(),
                next_try: None, gave_up: false, started_at: None, last: String::new(), shown: String::new(), outside_seen: None,
            }));
            app.manage(w.clone());

            let login_on = app.autolaunch().is_enabled().unwrap_or(false);
            let items = Items {
                status: MenuItem::with_id(app, "status", "◌ Checking…", false, None::<&str>)?,
                detail: MenuItem::with_id(app, "detail", format!("127.0.0.1:{}", settings.port), false, None::<&str>)?,
                start: MenuItem::with_id(app, "start", "Start server", false, None::<&str>)?,
                stop: MenuItem::with_id(app, "stop", "Stop server", false, None::<&str>)?,
                restart: MenuItem::with_id(app, "restart", "Restart server", false, None::<&str>)?,
                login: CheckMenuItem::with_id(app, "login", "Start when I log in", true, login_on, None::<&str>)?,
                keep: CheckMenuItem::with_id(app, "keep", "Keep the server running when Control quits", true, settings.keep_running, None::<&str>)?,
                window: CheckMenuItem::with_id(app, "window", "Open in Control's own window", true, settings.own_window, None::<&str>)?,
            };
            let open = MenuItem::with_id(app, "open", "Open Arkstead", true, None::<&str>)?;
            let log = MenuItem::with_id(app, "log", "Show the server log", true, None::<&str>)?;
            let settings_file = MenuItem::with_id(app, "settings", "Show Control's settings file", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Quit Control", true, None::<&str>)?;
            let sep = || PredefinedMenuItem::separator(app);
            let menu = Menu::with_items(app, &[
                &items.status, &items.detail, &sep()?, &open, &sep()?, &items.start, &items.stop, &items.restart, &sep()?,
                &items.login, &items.keep, &items.window, &sep()?, &log, &settings_file, &sep()?, &quit,
            ])?;

            let w2 = w.clone();
            let (login, keep, window) = (items.login.clone(), items.keep.clone(), items.window.clone());
            TrayIconBuilder::with_id("main")
                .icon_templated(Image::from_bytes(include_bytes!("../icons/tray.png"))?)
                .tooltip("Arkstead")
                .menu(&menu)
                .on_menu_event(move |app, ev| {
                    let w = &w2;
                    match ev.id().as_ref() {
                        "open" => open_pages(app, w),
                        "start" => { let mut g = w.lock().unwrap(); g.want = true; g.gave_up = false; g.crashes.clear(); g.next_try = None; }
                        "stop" => {
                            let mut g = w.lock().unwrap(); g.want = false;
                            if let Some(mut c) = g.child.take() { drop(g); stop_child(&mut c); }
                        }
                        "restart" => {
                            let mut g = w.lock().unwrap(); g.want = true; g.next_try = None;
                            if let Some(mut c) = g.child.take() { drop(g); stop_child(&mut c); }
                        }
                        "login" => {
                            let al = app.autolaunch();
                            let on = al.is_enabled().unwrap_or(false);
                            let _ = if on { al.disable() } else { al.enable() };
                            let _ = login.set_checked(al.is_enabled().unwrap_or(!on));
                        }
                        "keep" => {
                            let mut g = w.lock().unwrap(); g.settings.keep_running = !g.settings.keep_running;
                            let _ = keep.set_checked(g.settings.keep_running); save_settings(app, &g.settings);
                        }
                        "window" => {
                            let mut g = w.lock().unwrap(); g.settings.own_window = !g.settings.own_window;
                            let _ = window.set_checked(g.settings.own_window); save_settings(app, &g.settings);
                        }
                        "log" => { let p = log_file(app); if !p.exists() { let _ = File::create(&p); } let _ = app.opener().reveal_item_in_dir(p); }
                        "settings" => { let _ = app.opener().reveal_item_in_dir(config_file(app)); }
                        "quit" => app.exit(0),
                        _ => {}
                    }
                })
                .build(app)?;

            let h2 = h.clone();
            std::thread::spawn(move || loop {
                tick(&h2, &w, &items);
                std::thread::sleep(Duration::from_secs(2));
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Arkstead Control couldn't start")
        .run(|app, ev| match ev {
            // Closing the Arkstead window keeps Control in the menu bar; only Quit ends it.
            RunEvent::ExitRequested { api, code: None, .. } => api.prevent_exit(),
            RunEvent::Exit => {
                if let Some(w) = app.try_state::<Shared>() {
                    let mut g = w.lock().unwrap();
                    if !g.settings.keep_running {
                        if let Some(mut c) = g.child.take() { drop(g); stop_child(&mut c); }
                    }
                }
            }
            _ => {}
        });
}
