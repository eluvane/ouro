extern int next_value(void);

int distinct_conditions(int value)
{
	if (value > 0)
		return 1;
	else if (value < 0)
		return 2;
	return 0;
}

int distinct_branches(int value)
{
	if (value > 0)
		return 4;
	else
		return 5;
}

int effectful_operands(void)
{
	return next_value() > 0 && next_value() > 0;
}

int volatile_operands(volatile int *value)
{
	return *value > 0 && *value > 0;
}
