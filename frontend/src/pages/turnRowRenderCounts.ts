/**
 * 测试夹具：`ChatPage.turnRowMemo.test.tsx` 里 TurnRow 替身的**渲染次数**账本。
 *
 * 为什么单独一个模块而不是测试文件里的常量：替身由 `vi.mock` 工厂建立，而工厂被提升到
 * 文件顶部，读不到测试文件里后声明的变量。两边都 `import` 这同一个模块，拿到的是同一
 * 个 Map 实例 —— 工厂里 `new Map()` 会造出另一个实例，断言就永远读到 0（假绿）。
 *
 * 产品代码不引用它；只有那一条 memo 不变式测试用。
 */
export const renderCounts = new Map<string, number>();
