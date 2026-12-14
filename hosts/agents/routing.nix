# The routing table, scripts/agents/routing.json: which agent takes each kind
# of issue, at what effort, and who reviews whose work. This checks it against
# paperclip-spec.json and the Hermes agents' models, and renders it twice: as
# the coordinator's "Routing" section, and resolved for lane-fallback
# (./lane-fallback.nix), which moves an issue down its lanes.
#
# An issue's adapter override only ever sets the effort. Paperclip keeps an
# issue's override when the issue moves to its reviewer, so a model in it
# would run the reviewer on the writer's model.
{ lib, spec, table, hermes, familyOf, allowedEfforts }:
let
  agentNamed = lib.listToAttrs (map (a: lib.nameValuePair a.name a) spec.agents);
  # The setting each CLI adapter takes its effort from.
  effortKey = {
    claude_local = "effort";
    codex_local = "modelReasoningEffort";
    grok_local = "reasoningEffort";
  };
  harnessFamily = {
    claude_local = "Anthropic";
    codex_local = "OpenAI";
    grok_local = "xAI";
  };

  known = name: agentNamed ? ${name};
  adapterOf = name: agentNamed.${name}.adapterType;
  isHarness = name: known name && effortKey ? ${adapterOf name};
  hermesOf = name: hermes.${lib.toLower name} or null;
  isHermes = name: known name && adapterOf name == "hermes_gateway" && hermesOf name != null;
  familyOfAgent = name:
    if isHarness name then harnessFamily.${adapterOf name}
    else if isHermes name then familyOf (hermesOf name).model
    else null;

  classes = table.classes;
  names = lib.attrNames classes;
  reviewed = c: c.review or true;
  # A class can name a design reviewer, whose stage comes before the code
  # review's.
  designOf = c: c.design or null;
  lanes = lib.concatMap (c: c.lanes) (lib.attrValues classes);
  writers = lib.unique (lib.concatMap (c: map (l: l.agent) c.lanes) (lib.filter reviewed (lib.attrValues classes)));
  reviewerOf = writer:
    let family = familyOfAgent writer; in
    if family == null then null else table.reviewers.${family} or null;

  override = lane:
    if isHarness lane.agent && lane ? effort
    then { adapterConfig.${effortKey.${adapterOf lane.agent}} = lane.effort; }
    else null;

  errors =
    map (l: "${l.agent} isn't an agent in paperclip-spec.json") (lib.filter (l: !(known l.agent)) lanes)
    ++ map (l: "${l.agent} is neither a CLI agent nor a Hermes agent")
      (lib.filter (l: known l.agent && !(isHarness l.agent) && !(isHermes l.agent)) lanes)
    ++ map (l: "${l.agent}'s lane needs an effort") (lib.filter (l: isHarness l.agent && !(l ? effort)) lanes)
    ++ map (l: "${l.agent}'s lane can't set an effort: a Hermes agent keeps its own")
      (lib.filter (l: isHermes l.agent && l ? effort) lanes)
    ++ map (l: "${l.agent} at ${l.effort}: efforts go up to xhigh")
      (lib.filter (l: l ? effort && !(lib.elem l.effort allowedEfforts)) lanes)
    ++ map (c: "class ${c} has no lanes") (lib.filter (c: classes.${c}.lanes == [ ]) names)
    ++ map (w: "nobody reviews ${w}'s work") (lib.filter (w: known w && reviewerOf w == null) writers)
    ++ map (w: "${w}'s reviewer, ${reviewerOf w}, isn't an agent")
      (lib.filter (w: reviewerOf w != null && !(known (reviewerOf w))) writers)
    ++ map (w: "${w} and its reviewer, ${reviewerOf w}, are both ${familyOfAgent w}")
      (lib.filter (w: reviewerOf w != null && known (reviewerOf w)
        && familyOfAgent (reviewerOf w) == familyOfAgent w) writers)
    ++ lib.concatMap (name:
      let c = classes.${name}; d = designOf c; in
      lib.optional (d != null && !(known d)) "class ${name}'s design reviewer, ${d}, isn't an agent in paperclip-spec.json"
      ++ lib.optional (d != null && !(reviewed c)) "class ${name} has a design reviewer but no review stage"
      ++ lib.optional (d != null && lib.elem d (map (l: l.agent) c.lanes))
        "class ${name}'s design reviewer, ${d}, is also one of its lanes"
    ) names;

  laneLine = i: lane:
    let o = override lane; in
    "   ${toString (i + 1)}. ${lane.agent}, "
    + (if o == null then "at its own effort, no override" else "at ${lane.effort} effort: `${builtins.toJSON o}`");
  classBlock = name:
    let c = classes.${name}; in
    "- `${name}`: ${c.when}" + lib.optionalString (!(reviewed c)) " No review stage."
    + lib.optionalString (designOf c != null) " Design review by ${designOf c}, then code review." + "\n"
    + lib.concatStringsSep "\n" (lib.imap0 laneLine c.lanes);
in
{
  inherit errors;

  section = ''

    ## Routing

    Who takes an issue comes from this table, which Justin keeps in
    nixconfig's `scripts/agents/routing.json`; it changes there, not here.
    For every issue you assign:

    1. Pick its class below, and set the issue's `kvLabels` to
       `{"class": "<the class>"}`. That's how lane-fallback knows it.
    2. Assign it to the class's first lane, with that lane's override as the
       issue's `assigneeAdapterOverrides` (or none, where the lane says so).
       The override only sets the effort. Never put a model in it.
    3. For Claude Code, Codex or Grok Build, put the issue in the project
       named after its repo. Every repo of Justin's has one, and Paperclip
       gives the agent its own worktree there. Issues for the Hermes agents
       go in no project.
    4. Unless the class says no review stage, give the issue a review stage
       with the reviewer the writer has below. A class with a design review
       gets two stages in one list, the design reviewer's first, so the look
       passes before the code is read.

    If an agent's plan runs out partway, lane-fallback moves the issue to the
    class's next lane on its own and says so on the issue; you don't move it.

    ${lib.concatMapStringsSep "\n" classBlock names}

    Reviewers, by who writes. Code is always read by another model family:

    ${lib.concatMapStringsSep "\n" (w: "- ${w}'s work: ${reviewerOf w}") writers}
  '';

  # For lane-fallback: each class's lanes with their overrides, and each
  # writer's reviewer.
  resolved = {
    classes = lib.mapAttrs (name: c: {
      repo = c.repo or null;
      review = reviewed c;
      design = designOf c;
      lanes = map (lane: {
        inherit (lane) agent;
        harness = isHarness lane.agent;
        override = override lane;
      }) c.lanes;
    }) classes;
    reviewers = lib.genAttrs writers reviewerOf;
  };
}
