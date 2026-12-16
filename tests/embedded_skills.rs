use agent_skills::{DD_APM_SUB_SKILLS, DD_LLMO_SUB_SKILLS};

fn frontmatter_name(body: &str) -> &str {
    body.lines()
        .find_map(|line| line.strip_prefix("name:"))
        .map(str::trim)
        .unwrap_or("")
}

fn body<'a>(skills: &'a [(&str, &str)], key: &str) -> &'a str {
    skills
        .iter()
        .find(|(candidate, _)| *candidate == key)
        .unwrap_or_else(|| panic!("missing embedded skill {key}"))
        .1
}

#[test]
fn similar_observability_skills_keep_their_own_names() {
    let names = [
        "agent-observability-eval-bootstrap",
        "agent-observability-eval-pipeline",
        "agent-observability-experiment-analyzer",
        "agent-observability-experiment-bootstrap",
        "agent-observability-session-classify",
        "agent-observability-trace-rca",
        "agent-observability-replay-trace",
    ];

    for name in names {
        let skill = body(DD_LLMO_SUB_SKILLS, &format!("{name}/SKILL.md"));
        assert_eq!(frontmatter_name(skill), name);
    }
}

#[test]
fn reported_observability_descriptions_fit_copilot_limit() {
    let skills = [
        include_str!("../agent-observability/agent-observability-build-eval-from-annotations/SKILL.md"),
        include_str!("../agent-observability/agent-observability-eval-pipeline/SKILL.md"),
        include_str!("../agent-observability/agent-observability-replay-trace/SKILL.md"),
    ];

    for skill in skills {
        let frontmatter = skill.split("---").nth(1).expect("missing frontmatter");
        let mut lines = frontmatter.lines();
        let description = lines
            .find_map(|line| line.strip_prefix("description: "))
            .expect("missing description");
        let description = if description == ">-" {
            lines
                .take_while(|line| line.starts_with("  "))
                .map(str::trim)
                .collect::<Vec<_>>()
                .join(" ")
        } else {
            assert!(
                !description.starts_with(['>', '|']),
                "unsupported description format"
            );
            description.to_owned()
        };
        let length = description.encode_utf16().count();
        assert!(
            !description.is_empty() && length <= 1024,
            "{} description has {} characters",
            frontmatter_name(skill),
            length
        );
    }
}

#[test]
fn kubernetes_and_linux_copies_stay_distinct() {
    let pairs = [
        (
            "agent-install/SKILL.md",
            "Install the Datadog Agent on Kubernetes",
            "Install Datadog Agent on Linux",
        ),
        (
            "enable-ssi/SKILL.md",
            "Enable APM on Kubernetes",
            "Configure SSI and Unified Service Tags on Linux",
        ),
        (
            "verify-ssi/SKILL.md",
            "Verify APM SSI on Kubernetes",
            "Verify APM SSI on Linux",
        ),
        (
            "troubleshoot-ssi/SKILL.md",
            "Troubleshoot APM SSI on Kubernetes",
            "Troubleshoot APM SSI on Linux",
        ),
        (
            "onboarding-summary/SKILL.md",
            "tags: datadog,apm,kubernetes,ssi,summary,verification",
            "APM Onboarding Summary — Linux Host",
        ),
    ];

    for (leaf, kubernetes_marker, linux_marker) in pairs {
        let kubernetes = body(DD_APM_SUB_SKILLS, &format!("k8s-ssi/{leaf}"));
        let linux = body(DD_APM_SUB_SKILLS, &format!("linux-ssi/{leaf}"));
        assert_eq!(frontmatter_name(kubernetes), frontmatter_name(linux));
        assert_ne!(kubernetes, linux);
        assert!(
            kubernetes.contains(kubernetes_marker),
            "k8s-ssi/{leaf} lost its Kubernetes marker"
        );
        assert!(
            linux.contains(linux_marker),
            "linux-ssi/{leaf} lost its Linux marker"
        );
        assert!(
            !kubernetes.contains(linux_marker),
            "k8s-ssi/{leaf} contains the Linux copy"
        );
        assert!(
            !linux.contains(kubernetes_marker),
            "linux-ssi/{leaf} contains the Kubernetes copy"
        );
    }
}

/// Every `_shared/<path>` a SKILL.md names, anywhere in the repository.
///
/// The installer resolves these against the repository root rather than the
/// skill's own directory, which is what lets one copy serve every skill. A
/// path that names nothing is silently skipped at install time and the skill
/// dies later on a missing file, so it has to fail here instead.
fn shared_paths_named_in(skill: &str) -> Vec<String> {
    let mut found = Vec::new();
    let bytes = skill.as_bytes();
    for (start, _) in skill.match_indices("_shared/") {
        // A match inside a longer word is part of something else.
        if start > 0 && (bytes[start - 1].is_ascii_alphanumeric() || bytes[start - 1] == b'/') {
            continue;
        }
        let path: String = skill[start..]
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || "_./-".contains(*c))
            .collect();
        // Prose mentions the directory itself; only a file is installed.
        if path.rsplit('/').next().is_some_and(|name| name.contains('.')) {
            found.push(path.trim_end_matches('.').to_string());
        }
    }
    found.sort();
    found.dedup();
    found
}

#[test]
fn every_shared_file_a_skill_names_exists() {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"));
    let mut checked = 0;
    let mut missing = Vec::new();

    let mut queue = vec![root.to_path_buf()];
    while let Some(dir) = queue.pop() {
        for entry in std::fs::read_dir(&dir).expect("reading the repository") {
            let path = entry.expect("reading a directory entry").path();
            let name = path.file_name().unwrap_or_default().to_string_lossy().to_string();
            if path.is_dir() {
                if !matches!(name.as_str(), ".git" | "target" | "node_modules" | "__pycache__") {
                    queue.push(path);
                }
            } else if name == "SKILL.md" {
                let skill = std::fs::read_to_string(&path).expect("reading a SKILL.md");
                for shared in shared_paths_named_in(&skill) {
                    checked += 1;
                    if !root.join(&shared).is_file() {
                        missing.push(format!("{}: {shared}", path.display()));
                    }
                }
            }
        }
    }

    assert!(
        missing.is_empty(),
        "a SKILL.md names a shared file that does not exist:\n  {}",
        missing.join("\n  "),
    );
    assert!(checked > 0, "no SKILL.md names a _shared/ file; the scan is broken");
}

#[test]
fn kubernetes_opentelemetry_skills_pin_one_guide_revision() {
    // Before bumping, run `tools/check-k8s-otel-guide.sh <new revision>`: it checks the rule IDs and headings that
    // the skills cite, and lists the skill content waiting on upstream pull requests that the revision now includes.
    const GUIDE_REV: &str = "GUIDE_REV=e128a162aad660db8b8349c821ba69c0bd42a78d";
    let leaves = [
        "install-otel",
        "adapt-otel",
        "verify-otel",
        "troubleshoot-otel",
        "onboarding-summary-otel",
    ];

    for leaf in leaves {
        let skill = body(DD_APM_SUB_SKILLS, &format!("k8s-otel/{leaf}/SKILL.md"));
        assert_eq!(frontmatter_name(skill), leaf);

        let description = skill
            .lines()
            .find_map(|line| line.strip_prefix("description: "))
            .expect("missing description");
        let length = description.encode_utf16().count();
        assert!(
            length <= 1024,
            "k8s-otel/{leaf} description has {length} characters"
        );

        assert!(
            !skill.contains("opentelemetry-examples/main/"),
            "k8s-otel/{leaf} reads the guide from main instead of a pinned revision"
        );
        if skill.contains("GUIDE_REV=") {
            assert!(
                skill.contains(GUIDE_REV),
                "k8s-otel/{leaf} pins another guide revision"
            );
        }
    }
}

#[test]
fn docker_opentelemetry_skills_pin_one_guide_revision() {
    // The Docker Compose path needs the "Run the OpenTelemetry Collector outside Kubernetes" section of the guide,
    // complete from this revision. Before bumping, run `tools/check-k8s-otel-guide.sh <new revision>`, which also
    // checks these skills; align this revision with the k8s-otel one when both reach the same.
    const GUIDE_REV: &str = "GUIDE_REV=5d04e676726d37fc26f050439b85c0acaf34ccd7";
    let leaves = [
        "adapt-otel",
        "verify-otel",
        "troubleshoot-otel",
        "onboarding-summary-otel",
    ];

    for leaf in leaves {
        let skill = body(DD_APM_SUB_SKILLS, &format!("docker-otel/{leaf}/SKILL.md"));
        assert_eq!(frontmatter_name(skill), leaf);

        let description = skill
            .lines()
            .find_map(|line| line.strip_prefix("description: "))
            .expect("missing description");
        let length = description.encode_utf16().count();
        assert!(
            length <= 1024,
            "docker-otel/{leaf} description has {length} characters"
        );

        assert!(
            !skill.contains("opentelemetry-examples/main/"),
            "docker-otel/{leaf} reads the guide from main instead of a pinned revision"
        );
        if skill.contains("GUIDE_REV=") {
            assert!(
                skill.contains(GUIDE_REV),
                "docker-otel/{leaf} pins another guide revision"
            );
        }
        // The Docker Compose path doesn't use the Kubernetes tooling
        assert!(
            !skill.contains("kubectl "),
            "docker-otel/{leaf} contains a kubectl command"
        );
    }
}
