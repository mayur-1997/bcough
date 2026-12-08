#ifndef _SOFTMAX_H_
#define _SOFTMAX_H_

#include <stdint.h>

void softmax_q17p14_q15(const int32_t *vec_in, const uint16_t dim_vec, int16_t *p_out);

#endif // _SOFTMAX_H_
