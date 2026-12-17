bits 16
org 0xf0000
    cli
    cld
    xor ax,ax
    mov es,ax
    mov ds,ax
    ; Identity-map the first 2 MiB for the stack, test inputs and ROM.
    mov di,0x1000
    mov cx,3072
    xor eax,eax
    rep stosd
    mov dword [0x1000],0x2003
    mov dword [0x2000],0x3003
    mov dword [0x3000],0x83
    lgdt [cs:gdt_pointer - $$]
    mov eax,0x20
    mov cr4,eax
    mov eax,0x1000
    mov cr3,eax
    mov ecx,0xc0000080
    rdmsr
    or eax,0x100
    wrmsr
    mov eax,0x80000001
    mov cr0,eax
    jmp dword 8:start64
align 8
gdt:
    dq 0
    dq 0x00af9b000000ffff
    dq 0x00cf93000000ffff
gdt_pointer:
    dw 23
    dd gdt
bits 64
start64:
    mov ax,16
    mov ss,ax
    mov ds,ax
    mov es,ax
    ; Reserve Win64 shadow space. Fill the object and its guards with a sentinel.
    mov rsp,0x7ffe0
    mov edi,0x4000
    mov ecx,128
    mov rax,0xa5a5a5a5a5a5a5a5
    rep stosq
    xor eax,eax
    mov [0x4068],rax
    mov ecx,0x4000
    mov edx,0x4200
    call image + ENTRY
    ; Failures 2 through 7 identify the first failed check.
    mov ebx,2
    test eax,eax
    jnz finish
    inc ebx
    cmp rsp,0x7ffe0
    jne finish
    inc ebx
    lea rax,[rel image + UNLOAD]
    cmp [0x4068],rax
    jne finish
    mov ecx,0x4000
    call [0x4068]
    inc ebx
    cmp rsp,0x7ffe0
    jne finish
    inc ebx
    lea rax,[rel image + UNLOAD]
    cmp [0x4068],rax
    jne finish
    mov rax,0xa5a5a5a5a5a5a5a5
    mov [0x4068],rax
    mov edi,0x4000
    mov ecx,128
    inc ebx
    repe scasq
    jne finish
    mov ebx,42
finish:
    ; QEMU isa-debug-exit reports (value << 1) | 1 to the parent.
    mov dx,0xf4
    mov eax,ebx
    out dx,eax
    hlt
align 16
image:
    incbin "image.bin"
bits 16
times 0xfff0-($-$$) db 0
    jmp 0xf000:0
times 65536-($-$$) db 0
