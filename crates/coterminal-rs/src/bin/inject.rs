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

fn key_to_sequence(name: &str) -> Option<Vec<u8>> {
    let normalized = name.to_lowercase().replace('-', "+");
    let mut parts: Vec<&str> = normalized.split('+').collect();
    let base = parts.pop()?.trim_start_matches("arrow");
    let mut modifier = 0;
    for part in parts {
        let bit = match part {
            "shift" => 1,
            "alt" | "meta" => 2,
            "ctrl" | "control" => 4,
            _ => return None,
        };
        if modifier & bit != 0 {
            return None;
        }
        modifier |= bit;
    }
    let suffix = match base {
        "up" => Some('A'),
        "down" => Some('B'),
        "right" => Some('C'),
        "left" => Some('D'),
        "home" => Some('H'),
        "end" => Some('F'),
        _ => None,
    };
    if let Some(suffix) = suffix {
        return Some(
            if modifier == 0 {
                format!("\x1b[{}", suffix)
            } else {
                format!("\x1b[1;{}{}", modifier + 1, suffix)
            }
            .into_bytes(),
        );
    }
    let number = match base {
        "insert" => Some(2),
        "delete" | "del" => Some(3),
        "pageup" | "pgup" => Some(5),
        "pagedown" | "pgdn" => Some(6),
        _ => None,
    };
    if let Some(number) = number {
        return Some(
            if modifier == 0 {
                format!("\x1b[{}~", number)
            } else {
                format!("\x1b[{};{}~", number, modifier + 1)
            }
            .into_bytes(),
        );
    }
    if base == "tab" && modifier == 1 {
        return Some(b"\x1b[Z".to_vec());
    }
    if base.len() == 1 && base.as_bytes()[0].is_ascii_lowercase() {
        if modifier & 5 == 5 {
            return None;
        }
        let letter = base.as_bytes()[0];
        let value = if modifier & 4 != 0 {
            letter - 96
        } else if modifier & 1 != 0 {
            letter.to_ascii_uppercase()
        } else {
            letter
        };
        return Some(if modifier & 2 != 0 {
            vec![27, value]
        } else {
            vec![value]
        });
    }
    if modifier != 0 {
        return None;
    }
    match base {
        "enter" | "return" => Some(vec![13]),
        "space" => Some(vec![32]),
        "tab" => Some(vec![9]),
        "esc" | "escape" => Some(vec![27]),
        "backspace" => Some(vec![127]),
        _ => None,
    }
}

fn inject_key_name(fd: i32, name: &str, repeat: usize) -> Result<(), String> {
    let seq = key_to_sequence(name).ok_or_else(|| format!("Unknown key name: {}", name))?;
    for r in 0..repeat {
        write_bytes(fd, &seq)?;
        if repeat > 1 && r + 1 < repeat {
            sleep(Duration::from_millis(20));
        }
    }
    Ok(())
}

fn inject_keys_csv(fd: i32, csv: &str) -> Result<(), String> {
    let tokens: Vec<&str> = csv
        .split(',')
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect();
    if tokens.is_empty()
        || tokens.len() > 256
        || tokens.iter().any(|token| key_to_sequence(token).is_none())
    {
        return Err("Invalid key sequence".into());
    }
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
        eprintln!("Keys: arrows, home/end, pageup/pagedown, insert/delete with shift/ctrl/alt; shift+tab; ctrl/alt+letters");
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
                    repeat = match args[arg_idx + 1].parse::<usize>() {
                        Ok(value @ 1..=256) => value,
                        _ => {
                            eprintln!("repeat must be between 1 and 256");
                            std::process::exit(1);
                        }
                    };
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

#[cfg(test)]
mod tests {
    use super::key_to_sequence;

    #[test]
    fn xterm_modifier_protocol() {
        for (name, expected) in [
            ("Shift+Left", b"\x1b[1;2D".as_slice()),
            ("ctrl+right", b"\x1b[1;5C".as_slice()),
            ("alt+up", b"\x1b[1;3A".as_slice()),
            ("ctrl+shift+left", b"\x1b[1;6D".as_slice()),
            ("alt+ctrl+shift+end", b"\x1b[1;8F".as_slice()),
            ("shift+tab", b"\x1b[Z".as_slice()),
            ("ctrl+c", b"\x03".as_slice()),
            ("alt+x", b"\x1bx".as_slice()),
            ("control-home", b"\x1b[1;5H".as_slice()),
            ("shift+delete", b"\x1b[3;2~".as_slice()),
            ("pageup", b"\x1b[5~".as_slice()),
        ] {
            assert_eq!(key_to_sequence(name).as_deref(), Some(expected), "{name}");
        }
        for name in [
            "unknown",
            "shift+shift+left",
            "super+left",
            "ctrl+shift+a",
            "alt+enter",
            "",
            "+left",
        ] {
            assert!(key_to_sequence(name).is_none(), "{name}");
        }
    }
}
