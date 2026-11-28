//! `cec-engine`: the single executable of the league. It speaks UCI on
//! stdin/stdout; see `cec_engine::uci` for the protocol details.

fn main() {
    std::process::exit(cec_engine::uci::run_stdio());
}
