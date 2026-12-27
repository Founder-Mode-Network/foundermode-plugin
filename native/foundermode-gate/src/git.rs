use std::ffi::OsStr;
use std::fs::{self, File};
use std::io::{ErrorKind, Read};
use std::os::unix::io::AsRawFd;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const MAX_META_FILE_BYTES: u64 = 64 * 1024;
const MAX_CONFIG_FILE_BYTES: u64 = 4 * 1024 * 1024;
const MAX_CMD_OUTPUT_BYTES: usize = 8 * 1024 * 1024;

#[derive(Debug, Clone)]
pub struct GitDirs {
    pub toplevel: PathBuf,
    pub git_dir: PathBuf,
    pub common_dir: PathBuf,
}

#[derive(Debug, Clone)]
pub enum HeadRef {
    Branch { name: String, sha: Option<String> },
    Detached { sha: String },
}

pub fn expand_tilde(raw: &str) -> PathBuf {
    if raw == "~" {
        if let Ok(home) = std::env::var("HOME") {
            return PathBuf::from(home);
        }
    } else if let Some(rest) = raw.strip_prefix("~/") {
        if let Ok(home) = std::env::var("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    PathBuf::from(raw)
}

/// Safely read a regular file with a hard byte cap (rejects FIFOs, devices, sockets, huge files).
pub fn read_regular_file_capped(path: &Path, max_bytes: u64) -> Option<String> {
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() || meta.len() > max_bytes {
        return None;
    }
    let file = File::open(path).ok()?;
    let mut buf = Vec::with_capacity(meta.len().min(max_bytes) as usize);
    file.take(max_bytes + 1).read_to_end(&mut buf).ok()?;
    if (buf.len() as u64) > max_bytes {
        return None;
    }
    String::from_utf8(buf).ok()
}

/// Run a subprocess with a strict wall-clock timeout using zero-latency poll(2) + O_NONBLOCK.
pub fn run_cmd_timeout(program: &str, args: &[&str], cwd: &Path, timeout_ms: u64) -> Option<String> {
    let mut child = Command::new(program)
        .args(args)
        .current_dir(cwd)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;

    let mut stdout_pipe = child.stdout.take()?;
    let fd = stdout_pipe.as_raw_fd();
    unsafe {
        let flags = libc::fcntl(fd, libc::F_GETFL);
        if flags >= 0 {
            libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
        }
    }

    let deadline = Instant::now() + Duration::from_millis(timeout_ms);
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 8192];

    loop {
        let now = Instant::now();
        if now >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return None;
        }
        let rem_ms = (deadline - now).as_millis().min(i32::MAX as u128) as i32;
        let mut pfd = libc::pollfd {
            fd,
            events: libc::POLLIN,
            revents: 0,
        };
        let rc = unsafe { libc::poll(&mut pfd, 1, rem_ms) };
        if rc == 0 {
            let _ = child.kill();
            let _ = child.wait();
            return None;
        }
        if rc < 0 {
            let err = std::io::Error::last_os_error();
            if err.kind() == ErrorKind::Interrupted {
                continue;
            }
            let _ = child.kill();
            let _ = child.wait();
            return None;
        }
        loop {
            match stdout_pipe.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    let room = MAX_CMD_OUTPUT_BYTES.saturating_sub(buf.len());
                    if room > 0 {
                        buf.extend_from_slice(&chunk[..n.min(room)]);
                    }
                    if buf.len() >= MAX_CMD_OUTPUT_BYTES {
                        let _ = child.kill();
                        let _ = child.wait();
                        return None;
                    }
                }
                Err(e) if e.kind() == ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                Err(_) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
            }
        }
        if (pfd.revents & (libc::POLLHUP | libc::POLLERR | libc::POLLNVAL)) != 0 {
            // Drain any final buffered bytes
            loop {
                match stdout_pipe.read(&mut chunk) {
                    Ok(0) => break,
                    Ok(n) => {
                        let room = MAX_CMD_OUTPUT_BYTES.saturating_sub(buf.len());
                        if room > 0 {
                            buf.extend_from_slice(&chunk[..n.min(room)]);
                        }
                    }
                    Err(_) => break,
                }
            }
            break;
        }
    }

    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                std::thread::sleep(Duration::from_micros(200));
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    };

    if !status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&buf).trim().to_string())
}

pub fn run_git(args: &[&str], cwd: &Path) -> Option<String> {
    run_cmd_timeout("git", args, cwd, 1500)
}

/// Validate a git ref name does not contain path traversal segments or absolute paths.
fn is_safe_ref_name(ref_name: &str) -> bool {
    if ref_name.is_empty() || ref_name.starts_with('/') || ref_name.contains('\0') {
        return false;
    }
    for comp in Path::new(ref_name).components() {
        match comp {
            Component::Normal(_) => {}
            _ => return false,
        }
    }
    true
}

/// Direct .git/ discovery without spawning git.
/// Returns Some(Some(GitDirs)) if found, Some(None) if definitely not inside a work tree,
/// or None if ambiguous (caller should fall back to `git`).
pub fn find_git_dirs(cwd: &Path) -> Option<Option<GitDirs>> {
    if std::env::var_os("GIT_DIR").is_some() || std::env::var_os("GIT_WORK_TREE").is_some() {
        return None;
    }

    let mut cur = cwd.to_path_buf();
    loop {
        if cur.file_name() == Some(OsStr::new(".git")) {
            return Some(None);
        }
        let dot_git = cur.join(".git");
        if dot_git.is_dir() {
            let toplevel = fs::canonicalize(&cur).unwrap_or(cur);
            let common_dir = resolve_commondir(&dot_git)?;
            return Some(Some(GitDirs {
                toplevel,
                git_dir: dot_git,
                common_dir,
            }));
        }
        if dot_git.is_file() {
            let content = read_regular_file_capped(&dot_git, MAX_META_FILE_BYTES)?;
            let first = content.lines().next()?.trim();
            let raw_dir = first.strip_prefix("gitdir:")?.trim();
            if raw_dir.is_empty() {
                return None;
            }
            let raw_path = PathBuf::from(raw_dir);
            let git_dir = if raw_path.is_absolute() {
                raw_path
            } else {
                cur.join(raw_path)
            };
            let toplevel = fs::canonicalize(&cur).unwrap_or(cur);
            let common_dir = resolve_commondir(&git_dir)?;
            return Some(Some(GitDirs {
                toplevel,
                git_dir,
                common_dir,
            }));
        }
        if !cur.pop() {
            return Some(None);
        }
    }
}

fn resolve_commondir(git_dir: &Path) -> Option<PathBuf> {
    let commondir_file = git_dir.join("commondir");
    if commondir_file.is_file() {
        let rel = read_regular_file_capped(&commondir_file, MAX_META_FILE_BYTES)?;
        let trimmed = rel.trim();
        if !trimmed.is_empty() {
            let p = PathBuf::from(trimmed);
            return Some(if p.is_absolute() { p } else { git_dir.join(p) });
        }
    }
    Some(git_dir.to_path_buf())
}

fn resolve_ref_sha(git_dir: &Path, common_dir: &Path, ref_name: &str, depth: u8) -> Option<String> {
    if depth > 8 || !is_safe_ref_name(ref_name) {
        return None;
    }
    for base in [git_dir, common_dir] {
        let ref_path = base.join(ref_name);
        if let Some(raw) = read_regular_file_capped(&ref_path, MAX_META_FILE_BYTES) {
            let val = raw.trim();
            if let Some(target) = val.strip_prefix("ref:") {
                return resolve_ref_sha(git_dir, common_dir, target.trim(), depth + 1);
            }
            if (val.len() == 40 || val.len() == 64) && val.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Some(val.to_string());
            }
        }
    }
    let packed = common_dir.join("packed-refs");
    if let Some(content) = read_regular_file_capped(&packed, MAX_CONFIG_FILE_BYTES) {
        for line in content.lines() {
            if line.starts_with('#') || line.starts_with('^') {
                continue;
            }
            if let Some((sha, name)) = line.trim().split_once(' ') {
                if name == ref_name && (sha.len() == 40 || sha.len() == 64) {
                    return Some(sha.to_string());
                }
            }
        }
    }
    None
}

/// Read HEAD directly from .git/HEAD (returns None if reftable/unreadable -> fallback to git).
pub fn read_head(dirs: &GitDirs) -> Option<HeadRef> {
    if dirs.common_dir.join("reftable").is_dir() {
        return None;
    }
    let head_raw = read_regular_file_capped(&dirs.git_dir.join("HEAD"), MAX_META_FILE_BYTES)?;
    let trimmed = head_raw.trim();
    if let Some(rest) = trimmed.strip_prefix("ref:") {
        let ref_name = rest.trim();
        if ref_name == "refs/heads/.invalid" || !is_safe_ref_name(ref_name) {
            return None;
        }
        let sha = resolve_ref_sha(&dirs.git_dir, &dirs.common_dir, ref_name, 0);
        let branch = ref_name
            .strip_prefix("refs/heads/")
            .unwrap_or(ref_name)
            .to_string();
        return Some(HeadRef::Branch { name: branch, sha });
    }
    if (trimmed.len() == 40 || trimmed.len() == 64)
        && trimmed.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Some(HeadRef::Detached {
            sha: trimmed.to_string(),
        });
    }
    None
}

/// Fast (workspace_key, is_git_repo, head_sha) with automatic git fallback.
pub fn workspace_key_and_head(cwd: &Path) -> (String, bool, Option<String>) {
    if let Some(found) = find_git_dirs(cwd) {
        match found {
            None => return (cwd.to_string_lossy().to_string(), false, None),
            Some(dirs) => {
                if let Some(head) = read_head(&dirs) {
                    let sha = match head {
                        HeadRef::Branch { sha, .. } => sha,
                        HeadRef::Detached { sha } => Some(sha),
                    };
                    return (dirs.toplevel.to_string_lossy().to_string(), true, sha);
                }
            }
        }
    }
    if let Some(out) = run_git(&["rev-parse", "--show-toplevel", "HEAD"], cwd) {
        let lines: Vec<&str> = out.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
        if lines.len() >= 2 {
            let top = fs::canonicalize(lines[0])
                .unwrap_or_else(|_| PathBuf::from(lines[0]))
                .to_string_lossy()
                .to_string();
            return (top, true, Some(lines[1].to_string()));
        }
    }
    if let Some(top) = run_git(&["rev-parse", "--show-toplevel"], cwd) {
        let resolved = fs::canonicalize(&top)
            .unwrap_or_else(|_| PathBuf::from(&top))
            .to_string_lossy()
            .to_string();
        return (resolved, true, None);
    }
    (cwd.to_string_lossy().to_string(), false, None)
}

/// Read first [remote "origin"] url from .git/config directly; returns Err(()) if include directive needs fallback.
pub fn read_origin_url(common_dir: &Path) -> Result<Option<String>, ()> {
    let content =
        read_regular_file_capped(&common_dir.join("config"), MAX_CONFIG_FILE_BYTES).ok_or(())?;
    let mut in_origin = false;
    let mut found_url: Option<String> = None;

    for raw_line in content.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') || line.starts_with(';') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            let lower = line.to_ascii_lowercase();
            if lower.starts_with("[include") {
                return Err(());
            }
            in_origin = lower == "[remote \"origin\"]";
            continue;
        }
        if in_origin && found_url.is_none() {
            if let Some((k, v)) = line.split_once('=') {
                if k.trim().eq_ignore_ascii_case("url") {
                    let val = v.trim().trim_matches('"').to_string();
                    found_url = Some(val);
                }
            }
        }
    }

    Ok(found_url)
}

pub fn normalize_repo(remote_url: Option<&str>) -> Option<String> {
    let url = remote_url?.trim();
    if url.is_empty() {
        return None;
    }
    if let Some(rest) = url.strip_prefix("git@") {
        let (host, path) = rest.split_once(':')?;
        if host.is_empty() {
            return None;
        }
        return extract_owner_repo(path);
    }
    if let Some(rest) = url.strip_prefix("ssh://git@") {
        let (host, path) = rest.split_once('/')?;
        if host.is_empty() {
            return None;
        }
        return extract_owner_repo(path);
    }
    if let Some(rest) = url
        .strip_prefix("https://")
        .or_else(|| url.strip_prefix("http://"))
    {
        let (host, path) = rest.split_once('/')?;
        if host.is_empty() {
            return None;
        }
        return extract_owner_repo(path);
    }
    None
}

fn extract_owner_repo(path: &str) -> Option<String> {
    let stripped = path.strip_suffix(".git").unwrap_or(path);
    let mut parts = stripped.split('/');
    let owner = parts.next()?;
    let repo = parts.next()?;
    if owner.is_empty() || repo.is_empty() || parts.next().is_some() {
        return None;
    }
    Some(format!("{owner}/{repo}"))
}
