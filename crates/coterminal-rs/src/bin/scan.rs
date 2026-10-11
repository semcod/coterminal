use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::Path;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TerminalSession {
    pub pid: u32,
    pub name: String,
    pub cmdline: String,
    pub pts_dev: Option<String>,
    pub state: String,
    pub wchan: String,
    pub is_waiting: bool,
    pub busy_reason: Option<String>,
    pub cwd: Option<String>,
    pub window_id: Option<String>,
    pub window_title: Option<String>,
    pub display: Option<String>,
    pub terminal_app: Option<String>,
    pub tab_index: Option<u32>,
}

fn is_persistent_sidecar(comm: &str, cmdline: &str) -> bool {
    let c = comm.to_lowercase();
    let cl = cmdline.to_lowercase();
    if c == "twinerd-mcp" || c == "xtigervnc" || c == "openbox" || c == "websockify" {
        return true;
    }
    if cl.contains("mcp-client") || c.contains("mcp") || cl.contains("subllm.gateway_stdio") {
        return true;
    }
    if cl.contains("language-server") || cl.contains("pyright") || cl.contains("gopls") || cl.contains("rust-analyzer") {
        return true;
    }
    false
}

const ACTIVE_COMMANDS: &[&str] = &[
    "bash", "sh", "zsh", "python", "git", "gh", "pytest", "cargo", "make",
    "npm", "node", "docker", "curl", "wget", "uv", "pip", "mypy", "ruff",
    "find", "grep", "dpkg", "apt",
];

const TARGET_AGENTS: &[&str] = &["codex", "agy", "claude"];
const IGNORED_EMULATORS: &[&str] = &[
    "xterm", "gnome-terminal", "gnome-terminal-server", "ptyxis",
    "alacritty", "kitty", "konsole", "xfce4-terminal", "bash", "zsh", "sh",
];

#[derive(Debug, Clone)]
struct ProcStat {
    pid: u32,
    comm: String,
    state: char,
    ppid: u32,
    tty_nr: i32,
    starttime: u64,
}

fn parse_stat_line(content: &str) -> Option<ProcStat> {
    let c_start = content.find('(')?;
    let c_end = content.rfind(')')?;
    let pid: u32 = content[..c_start].trim().parse().ok()?;
    let comm = content[c_start + 1..c_end].to_string();
    let rest = content[c_end + 2..].trim();
    let fields: Vec<&str> = rest.split_whitespace().collect();
    if fields.len() < 5 {
        return None;
    }
    let state = fields[0].chars().next().unwrap_or('?');
    let ppid: u32 = fields[1].parse().ok()?;
    let tty_nr: i32 = fields[4].parse().ok()?;
    let starttime: u64 = if fields.len() > 19 {
        fields[19].parse().unwrap_or(0)
    } else {
        0
    };
    Some(ProcStat {
        pid,
        comm,
        state,
        ppid,
        tty_nr,
        starttime,
    })
}

fn get_cmdline(pid: u32) -> String {
    let path = format!("/proc/{}/cmdline", pid);
    match fs::read(path) {
        Ok(raw) => {
            let mut s = String::with_capacity(raw.len());
            for &b in &raw {
                if b == 0 {
                    s.push(' ');
                } else {
                    s.push(b as char);
                }
            }
            s.trim().to_string()
        }
        Err(_) => String::new(),
    }
}

fn has_running_thread(pid: u32) -> bool {
    let task_dir = format!("/proc/{}/task", pid);
    if let Ok(entries) = fs::read_dir(task_dir) {
        for entry in entries.flatten() {
            let stat_file = entry.path().join("stat");
            if let Ok(content) = fs::read_to_string(stat_file) {
                if let Some(c_end) = content.rfind(')') {
                    let rest = &content[c_end + 2..];
                    if let Some(st) = rest.split_whitespace().next() {
                        if st == "R" {
                            return true;
                        }
                    }
                }
            }
        }
    }
    false
}

fn get_active_child_tasks(
    root_pid: u32,
    ppid_map: &HashMap<u32, Vec<u32>>,
    info_map: &HashMap<u32, (String, char, String)>,
) -> Vec<(u32, String, char)> {
    let mut active = Vec::new();
    let mut queue = match ppid_map.get(&root_pid) {
        Some(v) => v.clone(),
        None => Vec::new(),
    };

    while let Some(curr) = queue.pop() {
        if let Some((comm, st, cmdline)) = info_map.get(&curr) {
            if !is_persistent_sidecar(comm, cmdline) {
                let comm_lower = comm.to_lowercase();
                let is_active_cmd = ACTIVE_COMMANDS.iter().any(|&c| comm_lower.contains(c));
                if *st == 'R' || *st == 'D' || is_active_cmd {
                    active.push((curr, comm.clone(), *st));
                }
            }
        }
        if let Some(children) = ppid_map.get(&curr) {
            queue.extend(children);
        }
    }
    active
}

fn detect_terminal_app(
    pid: u32,
    ppid_rev: &HashMap<u32, u32>,
    info_map: &HashMap<u32, (String, char, String)>,
) -> String {
    let mut curr = pid;
    for _ in 0..8 {
        if let Some(&ppid) = ppid_rev.get(&curr) {
            if ppid <= 1 {
                break;
            }
            if let Some((comm, _, _)) = info_map.get(&ppid) {
                let c = comm.to_lowercase();
                if c.contains("gnome-terminal") {
                    return "gnome-terminal".to_string();
                } else if c.contains("xterm") {
                    return "xterm".to_string();
                } else if c.contains("tmux") {
                    return "tmux".to_string();
                } else if c.contains("screen") {
                    return "screen".to_string();
                } else if c.contains("alacritty") {
                    return "alacritty".to_string();
                } else if c.contains("kitty") {
                    return "kitty".to_string();
                } else if c.contains("wezterm") {
                    return "wezterm".to_string();
                } else if c.contains("konsole") {
                    return "konsole".to_string();
                } else if c.contains("xfce4") {
                    return "xfce4-terminal".to_string();
                } else if c.contains("ptyxis") {
                    return "ptyxis".to_string();
                } else if c.contains("pycharm") || c.contains("idea") {
                    return "pycharm".to_string();
                }
            }
            curr = ppid;
        } else {
            break;
        }
    }
    "unknown".to_string()
}

pub fn scan_sessions() -> Vec<TerminalSession> {
    let mut ppid_map: HashMap<u32, Vec<u32>> = HashMap::new();
    let mut ppid_rev: HashMap<u32, u32> = HashMap::new();
    let mut info_map: HashMap<u32, (String, char, String)> = HashMap::new();
    let mut stat_map: HashMap<u32, ProcStat> = HashMap::new();
    let mut raw_stats: Vec<ProcStat> = Vec::new();

    let proc_dir = Path::new("/proc");
    if let Ok(entries) = fs::read_dir(proc_dir) {
        for entry in entries.flatten() {
            let file_name = entry.file_name();
            let name_str = file_name.to_string_lossy();
            if name_str.chars().all(|c| c.is_ascii_digit()) {
                let stat_path = entry.path().join("stat");
                if let Ok(content) = fs::read_to_string(&stat_path) {
                    if let Some(stat) = parse_stat_line(&content) {
                        ppid_map.entry(stat.ppid).or_default().push(stat.pid);
                        ppid_rev.insert(stat.pid, stat.ppid);
                        let cmdline = get_cmdline(stat.pid);
                        info_map.insert(stat.pid, (stat.comm.clone(), stat.state, cmdline));
                        stat_map.insert(stat.pid, stat.clone());
                        raw_stats.push(stat);
                    }
                }
            }
        }
    }

    // Map GNOME Terminal tabs directly in Rust in ~0.05ms
    let mut gnome_tabs: HashMap<String, u32> = HashMap::new();
    let mut gnome_server_pid: Option<u32> = None;
    for (pid, (comm, _, cmdline)) in &info_map {
        let c = comm.to_lowercase();
        let cl = cmdline.to_lowercase();
        if (c.starts_with("gnome-terminal") && (cl.contains("gnome-terminal-server") || cl.contains("server")))
            || c == "gnome-terminal-"
        {
            gnome_server_pid = Some(*pid);
            break;
        }
    }
    if let Some(srv_pid) = gnome_server_pid {
        if let Some(children) = ppid_map.get(&srv_pid) {
            let mut tab_procs: Vec<(u32, u64, String)> = Vec::new();
            for &cpid in children {
                if let Some(st) = stat_map.get(&cpid) {
                    if st.tty_nr > 0 {
                        let major = (st.tty_nr >> 8) & 0xFFF;
                        let minor = (st.tty_nr & 0xFF) | ((st.tty_nr >> 12) & 0xFFF00);
                        if major == 136 {
                            tab_procs.push((cpid, st.starttime, format!("/dev/pts/{}", minor)));
                        }
                    }
                }
            }
            tab_procs.sort_by_key(|x| x.1);
            for (idx, (_, _, pts)) in tab_procs.into_iter().enumerate() {
                gnome_tabs.insert(pts, idx as u32);
            }
        }
    }

    let mut sessions = Vec::new();

    for stat in raw_stats {
        let comm_lower = stat.comm.to_lowercase();
        if IGNORED_EMULATORS.iter().any(|&e| e == comm_lower) {
            continue;
        }

        let cmdline = match info_map.get(&stat.pid) {
            Some((_, _, cl)) => cl.clone(),
            None => String::new(),
        };
        let cmd_lower = cmdline.to_lowercase();

        let is_target = TARGET_AGENTS.iter().any(|&a| comm_lower.contains(a) || cmd_lower.contains(a));
        if !is_target {
            continue;
        }

        if cmdline.contains("mcp-client") {
            continue;
        }
        if comm_lower.contains("python") && !TARGET_AGENTS.iter().any(|&a| cmdline.starts_with(a) || cmdline.contains(&format!(" {} ", a))) {
            continue;
        }

        // TTY resolution
        let pts_dev = if stat.tty_nr > 0 {
            let major = (stat.tty_nr >> 8) & 0xFFF;
            let minor = (stat.tty_nr & 0xFF) | ((stat.tty_nr >> 12) & 0xFFF00);
            if major == 136 {
                Some(format!("/dev/pts/{}", minor))
            } else {
                None
            }
        } else {
            None
        };

        // Must have an interactive terminal PTS
        let pts_str = match pts_dev {
            Some(ref p) => p.clone(),
            None => continue,
        };

        let wchan = fs::read_to_string(format!("/proc/{}/wchan", stat.pid))
            .unwrap_or_default()
            .trim()
            .to_string();

        let cwd = fs::read_link(format!("/proc/{}/cwd", stat.pid))
            .ok()
            .map(|p| p.to_string_lossy().to_string());

        let mut is_waiting = (stat.state == 'S' || stat.state == 'I')
            && matches!(
                wchan.as_str(),
                "futex_do_wait" | "wait_woken" | "n_tty_read" | "read_chan" | "ep_poll"
            );

        let mut busy_reason = None;
        if !is_waiting {
            busy_reason = Some(format!(
                "os_state:{}/{}",
                stat.state,
                if wchan.is_empty() { "active" } else { &wchan }
            ));
        } else {
            let active_tasks = get_active_child_tasks(stat.pid, &ppid_map, &info_map);
            if !active_tasks.is_empty() {
                is_waiting = false;
                busy_reason = Some(format!("child_task:{}", active_tasks[0].1));
            } else if has_running_thread(stat.pid) {
                is_waiting = false;
                busy_reason = Some("thread_running".to_string());
            }
        }

        let terminal_app = detect_terminal_app(stat.pid, &ppid_rev, &info_map);
        let tab_index = if terminal_app == "gnome-terminal" {
            gnome_tabs.get(&pts_str).copied()
        } else {
            None
        };

        sessions.push(TerminalSession {
            pid: stat.pid,
            name: stat.comm,
            cmdline,
            pts_dev: Some(pts_str),
            state: stat.state.to_string(),
            wchan,
            is_waiting,
            busy_reason,
            cwd,
            window_id: None,
            window_title: None,
            display: None,
            terminal_app: Some(terminal_app),
            tab_index,
        });
    }

    sessions.sort_by_key(|s| s.pid);
    sessions
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let waiting_only = args.iter().any(|a| a == "--waiting-only");
    let table_mode = args.iter().any(|a| a == "--table");

    let mut sessions = scan_sessions();
    if waiting_only {
        sessions.retain(|s| s.is_waiting);
    }

    if table_mode {
        println!("{:<8} {:<8} {:<12} {:<16} {:<5} {:<5} {:<24} {}", "PID", "AGENT", "TTY", "APP", "TAB", "STATE", "STATUS", "CWD");
        println!("{}", "-".repeat(95));
        for s in &sessions {
            let status = if s.is_waiting {
                "WAITING".to_string()
            } else {
                format!("BUSY ({})", s.busy_reason.as_deref().unwrap_or("active"))
            };
            let cwd = s.cwd.as_deref().unwrap_or("~");
            let tty = s.pts_dev.as_deref().unwrap_or("-");
            let app = s.terminal_app.as_deref().unwrap_or("-");
            let tab = match s.tab_index {
                Some(idx) => format!("#{}", idx),
                None => "-".to_string(),
            };
            println!("{:<8} {:<8} {:<12} {:<16} {:<5} {:<5} {:<24} {}", s.pid, s.name, tty, app, tab, s.state, status, cwd);
        }
    } else {
        match serde_json::to_string(&sessions) {
            Ok(json_str) => println!("{}", json_str),
            Err(e) => {
                eprintln!("JSON serialization error: {}", e);
                std::process::exit(1);
            }
        }
    }
}
