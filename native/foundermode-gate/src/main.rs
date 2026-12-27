mod context;
mod git;
mod milestone;
mod redact;
mod sha1;

use std::env;
use std::process::ExitCode;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("Usage: foundermode-gate <milestone|redact|context|--version> [args...]");
        return ExitCode::from(1);
    }

    match args[0].as_str() {
        "milestone" => ExitCode::from(milestone::run(&args[1..])),
        "redact" => ExitCode::from(redact::run(&args[1..])),
        "context" => ExitCode::from(context::run(&args[1..])),
        "--version" | "-V" => {
            println!("foundermode-gate {VERSION}");
            ExitCode::SUCCESS
        }
        "-h" | "--help" => {
            println!("foundermode-gate {VERSION}");
            println!("Subcommands: milestone, redact, context");
            ExitCode::SUCCESS
        }
        other => {
            eprintln!("Unknown subcommand: {other}");
            ExitCode::from(1)
        }
    }
}
