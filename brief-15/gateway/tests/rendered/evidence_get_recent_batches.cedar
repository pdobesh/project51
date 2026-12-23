permit (
  principal is AgentCore::IamEntity,
  action == AgentCore::Action::"evidence___get_recent_batches",
  resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"
)
when {
  (
    principal.id == "arn:aws:sts::111122223333:assumed-role/rl-data-agent"
    || principal.id like "arn:aws:sts::111122223333:assumed-role/rl-data-agent/*"
  )
  && context.input.days >= 1
  && context.input.days <= 14
};
