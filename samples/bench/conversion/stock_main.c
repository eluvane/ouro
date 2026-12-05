#define main ouro_conversion_stock_main
#include "bootstrap.c"
#undef main

void ouro_trace_start(void);
void ouro_phase_start(void);

int main(int argc, char **argv)
{
	ouro_trace_start();
	ouro_phase_start();
	return ouro_conversion_stock_main(argc, argv);
}
