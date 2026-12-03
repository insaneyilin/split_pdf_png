import os
import sys
import math
from PyPDF2 import PdfReader, PdfWriter


def split_pdf_average(input_pdf_path, n, output_dir=None):
    """
    将PDF文件按页数平均分成n份
    
    参数:
        input_pdf_path: 输入PDF文件路径
        n: 分割的份数
        output_dir: 输出目录，默认为输入文件所在目录
    """
    # 检查文件是否存在
    if not os.path.exists(input_pdf_path):
        raise FileNotFoundError(f"文件不存在: {input_pdf_path}")
    
    # 检查n是否有效
    if n <= 0:
        raise ValueError("分割份数必须大于0")
    
    # 设置输出目录
    if output_dir is None:
        output_dir = os.path.dirname(input_pdf_path)
        if output_dir == '':
            output_dir = '.'
    
    os.makedirs(output_dir, exist_ok=True)
    
    # 读取PDF文件
    reader = PdfReader(input_pdf_path)
    total_pages = len(reader.pages)
    
    print(f"PDF总页数: {total_pages}")
    print(f"分割份数: {n}")
    
    if total_pages < n:
        print(f"警告: PDF页数({total_pages})少于分割份数({n})，将只生成{total_pages}个文件")
        n = total_pages
    
    # 计算每份的页数
    pages_per_part = total_pages / n
    
    # 生成输出文件名的基础名称
    base_name = os.path.splitext(os.path.basename(input_pdf_path))[0]
    
    current_page = 0
    for i in range(n):
        writer = PdfWriter()
        
        # 计算这一份的起始和结束页
        start_page = i * pages_per_part
        end_page = min((i + 1) * pages_per_part, total_pages)
        
        # 整数起始和结束页
        start_page_int = math.floor(start_page)
        end_page_int = math.ceil(end_page)
        
        # 如果最后一部分，确保包含最后一页
        if i == n - 1:
            end_page_int = total_pages
        
        # 添加页面到新的PDF
        for page_num in range(start_page_int, end_page_int):
            writer.add_page(reader.pages[page_num])
        
        # 生成输出文件名
        output_filename = f"{base_name}_part_{i+1:03d}.pdf"
        output_path = os.path.join(output_dir, output_filename)
        
        # 保存文件
        with open(output_path, 'wb') as output_file:
            writer.write(output_file)
        
        print(f"已生成: {output_filename} (页数: {end_page_int - start_page_int}, 页码: {start_page_int+1}-{end_page_int})")
    
    print(f"\n完成！共生成 {n} 个PDF文件")


def main():
    """命令行入口函数"""
    if len(sys.argv) < 3:
        print("使用方法: python split_pdf.py <PDF文件路径> <分割份数> [输出目录]")
        print("示例: python split_pdf.py document.pdf 3")
        print("      python split_pdf.py document.pdf 4 ./output")
        sys.exit(1)
    
    input_pdf = sys.argv[1]
    
    try:
        n = int(sys.argv[2])
    except ValueError:
        print("错误: 分割份数必须是整数")
        sys.exit(1)
    
    output_dir = sys.argv[3] if len(sys.argv) > 3 else None
    
    try:
        split_pdf_average(input_pdf, n, output_dir)
    except Exception as e:
        print(f"错误: {e}")
        sys.exit(1)


if __name__ == "__main__":
    # 如果直接运行脚本，使用命令行参数
    # 也可以直接调用函数
    main()
    
    # 使用示例：
    # split_pdf_average("example.pdf", 3)
    # split_pdf_average("example.pdf", 3, "./output_folder")
