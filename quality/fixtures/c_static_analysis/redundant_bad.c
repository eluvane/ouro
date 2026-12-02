int repeated_condition(int value)
{
	if (value > 0)
		return 1;
	else if (value > 0)
		return 2;
	return 0;
}

int repeated_branches(int value)
{
	if (value > 0)
		return 4;
	else
		return 4;
}

int repeated_operand(int value)
{
	return value > 0 && value > 0;
}
