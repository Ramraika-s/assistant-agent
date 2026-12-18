pub mod command_policy;
pub mod path_policy;
pub mod types;

pub use command_policy::evaluate_command;
pub use path_policy::{
    canonical_protected_dirs, evaluate_path, expand_tilde, is_git_hooks_path, is_within,
    normalize_lexical, resolve_canonical_path, resolve_home_dir,
};
pub use types::{
    CodingPolicy, CommandDecision, DEFAULT_ALLOWED_COMMANDS, DEFAULT_PROTECTED_DIRECTORIES, PathOp,
    PathVerdict, PolicyError,
};
