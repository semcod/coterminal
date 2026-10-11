use std::env;
use std::fs::OpenOptions;
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::io::AsRawFd;
use std::thread::sleep;
use std::time::Duration;

fn write_bytes(fd: i32, bytes: &[u8]) -> Result<(), String> {
    for &b in bytes {
        let ret = unsafe { libc::ioctl(fd, libc::TIOCSTI, &b as *const u8) };
        if ret < 0 {
            let err = std::io::Error::last_os_error();
            return Err(format!("ioctl TIOCSTI error: {}", err));
        }
    }
    Ok(())
}

fn key_to_sequence(name: &str) -> Option<&'static [u8]> {
    match name.to_lowercase().as_str() {
        "up" => Some(b"\x1b[A"),
        "down" => Some(b"\x1b[B"),
        "right" => Some(b"\x1b[C"),
        "left" => Some(b"\x1b[D"),
        "enter" | "return" => Some(b"\r"),
        "space" => Some(b" "),
        "tab" => Some(b"\t"),
        "escape" | "esc" => Some(b"\x1b"),
        "backspace" => Some(b"\x7f"),
        _ => None,
    }
}

fn inject_key_name(fd: i32, name: &str, repeat: usize) -> Result<(), String> {
    let seq = key_to_sequence(name).ok_or_else(|| format!("Unknown key name: {}", name))?;
    for r in 0..repeat {
        write_bytes(fd, seq)?;
        if repeat > 1 && r + 1 < repeat {
            sleep(Duration::from_millis(20));
        }
    }
    Ok(())
}

fn inject_keys_csv(fd: i32, csv: &str) -> Result<(), String> {
    let tokens: Vec<&str> = csv.split(',').map(|s| s.trim()).filter(|s| !s.is_empty()).collect();
    for (i, token) in tokens.iter().enumerate() {
        inject_key_name(fd, token, 1)?;
        if i + 1 < tokens.len() {
            sleep(Duration::from_millis(25));
        }
    }
    Ok(())
}

fn unescape_raw(raw: &str) -> Vec<u8> {
    let mut out = Vec::new();
    let mut chars = raw.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '\\' {
            match chars.next() {
                Some('e') => out.push(0x1b),
                Some('r') => out.push(b'\r'),
                Some('n') => out.push(b'\n'),
                Some('t') => out.push(b'\t'),
                Some('\\') => out.push(b'\\'),
                Some('0') => out.push(0),
                Some(other) => {
                    out.push(b'\\');
                    let mut b = [0; 4];
                    out.extend_from_slice(other.encode_utf8(&mut b).as_bytes());
                }
                None => out.push(b'\\'),
            }
        } else {
            let mut b = [0; 4];
            out.extend_from_slice(ch.encode_utf8(&mut b).as_bytes());
        }
    }
    out
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 {
        eprintln!("Usage:");
        eprintln!("  {} <pts_device> <text>", args[0]);
        eprintln!("  {} <pts_device> --no-enter <text>", args[0]);
        eprintln!("  {} <pts_device> --key <key_name> [--repeat N]", args[0]);
        eprintln!("  {} <pts_device> --keys <key1,key2,...>", args[0]);
        eprintln!("  {} <pts_device> --raw <escaped_string>", args[0]);
        eprintln!("Keys supported: up, down, left, right, enter, space, tab, esc, backspace");
        std::process::exit(1);
    }

    let pts_path = &args[1];
    let file = match OpenOptions::new()
        .write(true)
        .custom_flags(libc::O_NONBLOCK)
        .open(pts_path)
    {
        Ok(f) => f,
        Err(e) => {
            eprintln!("open pts '{}' failed: {}", pts_path, e);
            std::process::exit(2);
        }
    };
    let fd = file.as_raw_fd();

    let mut append_enter = true;
    let mut arg_idx = 2;

    while arg_idx < args.len() {
        match args[arg_idx].as_str() {
            "--no-enter" => {
                append_enter = false;
                arg_idx += 1;
            }
            "--key" => {
                if arg_idx + 1 >= args.len() {
                    eprintln!("Missing key name after --key");
                    std::process::exit(1);
                }
                let kname = &args[arg_idx + 1];
                let mut repeat = 1;
                arg_idx += 2;
                if arg_idx + 1 < args.len() && args[arg_idx] == "--repeat" {
                    repeat = args[arg_idx + 1].parse().unwrap_or(1).max(1);
                    arg_idx += 2;
                }
                if let Err(e) = inject_key_name(fd, kname, repeat) {
                    eprintln!("{}", e);
                    std::process::exit(3);
                }
                append_enter = false;
            }
            "--keys" => {
                if arg_idx + 1 >= args.len() {
                    eprintln!("Missing keys after --keys");
                    std::process::exit(1);
                }
                let csv = &args[arg_idx + 1];
                arg_idx += 2;
                if let Err(e) = inject_keys_csv(fd, csv) {
                    eprintln!("{}", e);
                    std::process::exit(3);
                }
                append_enter = false;
            }
            "--raw" => {
                if arg_idx + 1 >= args.len() {
                    eprintln!("Missing raw string after --raw");
                    std::process::exit(1);
                }
                let raw_str = &args[arg_idx + 1];
                arg_idx += 2;
                let bytes = unescape_raw(raw_str);
                if let Err(e) = write_bytes(fd, &bytes) {
                    eprintln!("{}", e);
                    std::process::exit(3);
                }
                append_enter = false;
            }
            _ => {
                // Text argument
                let text = &args[arg_idx];
                arg_idx += 1;
                let bytes = text.as_bytes();
                if let Err(e) = write_bytes(fd, bytes) {
                    eprintln!("{}", e);
                    std::process::exit(3);
                }
                if append_enter {
                    if let Err(e) = write_bytes(fd, b"\r") {
                        eprintln!("Failed to write CR enter: {}", e);
                        std::process::exit(3);
                    }
                }
            }
        }
    }
}
