permit (
  principal is AgentCore::IamEntity,
  action == AgentCore::Action::"metric___describe_dataset",
  resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-data-tools-abcdefghij"
)
when {
  principal.id == "arn:aws:sts::111122223333:assumed-role/rl-data-agent"
  || principal.id like "arn:aws:sts::111122223333:assumed-role/rl-data-agent/*"
  || principal.id == "arn:aws:sts::111122223333:assumed-role/rl-data-eval"
  || principal.id like "arn:aws:sts::111122223333:assumed-role/rl-data-eval/*"
};
